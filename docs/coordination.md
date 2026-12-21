# 工作区协调与共享环境租约

几个开发线（以及各自的编码会话）共用一个工作区时，协调状态不应该只存在某个会话的上下文里。`dyro coord` 和 `dyro env` 把这些状态写进工作区的 `.dyro/coord/`。两组命令都是可选的：不用它们的工作区，行为不变。

## 边界

- Dyro 只记录声明：谁、在哪个窗口、说了什么，以及谁记下的。它不验证身份。
- 花费额度只约束经过 `dyro coord spend` 登记的花费。
- 推送检查只约束 Dyro 自己发起的推送，普通 `git push` 不受影响。
- 记录里不存凭据：文本疑似含凭据时，Dyro 拒绝写入。
- 记录只追加不修改，改错用 `dyro coord void <编号> --reason …` 作废。

## 协调记录

```bash
dyro coord set --name lead --by alice --yes
dyro coord ask --question "先发 A 还是 B？" --option A --option B --recommend A --lines web-redesign --by lead --yes
dyro coord decide --said "先发 A" --said-in "web-redesign 窗口" --understood "本周只发 A" --resolves dec_1 --lines web-redesign --by lead --yes
dyro coord quota --line web-redesign --amount 100 --given-in "web-redesign 窗口" --said "这周 100 以内" --by lead --yes
dyro coord spend --line web-redesign --purpose "渲染一段样片" --estimate 20 --approver lead --by lead --yes
dyro coord show --line web-redesign
dyro coord brief --since-hours 12
```

一周从周一到周日，按工作区统一的时区计算：

```toml
[coord]
timezone = "Asia/Shanghai"   # 可选；不填就用运行 Dyro 的那台机器的本地时区
```

几个会话分别在不同时区的机器（或 `TZ=UTC` 的无界面环境）上记账时，必须配置这一项，否则同一时刻可能被分到不同的周。同一周以最后一次登记的额度为准。一笔花费没结算前按预估计入，结算后按实际计入。

## 共享环境

先在 `dyro.toml` 声明环境：

```toml
[environments.staging]
repositories = ["api", "worker"]
triggers = ["deploy/*", "hotfix/*"]
```

`triggers` 是 fnmatch 模式。推送匹配的分支，就会把对应仓库部署到这个环境。

```bash
dyro env claim staging --line web-redesign --repos api --hours 4 --purpose "联调" --by lead --yes
dyro env status staging
dyro env release staging --line web-redesign --by lead --yes
```

`claim` 记下的"登记版本"，是开发线在登记那一刻的分支 tip，不是环境里实际在跑的版本：登记之后又提交了新内容再推送，这里不会更新。同一条线再登记一次，就刷新版本和期限。用 `env push` 推送后会另记"推送版本"；环境里实际在跑的版本用 `env probe` 读回。

部署的不是开发线自己的分支时（比如热修分支），用 `--ref` 写明，登记版本就取那个分支或提交：

```bash
dyro env claim staging --line web-redesign --repos api --ref api=hotfix/login --hours 4 --purpose "热修验证" --by lead --yes
```

`--ref` 按仓库写，可以重复；分支名在本地仓库里解析，远端分支写成 `origin/<分支>`，Dyro 不会替你 fetch。它只改登记的版本，不影响 `env push`：`env push` 推送的始终是开发线分支。写了 `--ref` 的仓库不再沿用之前的推送版本；下次不带 `--ref` 登记，就回到开发线分支的 tip。

接管（`--take-over`）会等正在进行的 Dyro 推送结束后再写入。租约释放或过期后，仓库可以被别人登记；但环境里仍然是最后推送的那个版本，所以混用检查认的是最后登记的线。

### 推送与读回

配置 `push_branch` 后，`env push` 把开发线持有的仓库推到这个分支，触发部署：

```toml
[environments.staging]
repositories = ["api", "worker"]
triggers = ["deploy/*", "hotfix/*"]
push_branch = "deploy/{line}"      # 必须恰好含一个 {line}，推送时换成开发线 id
deploying = ["deployctl", "busy"]  # 可选；退出码 0 表示正在部署，1 表示没有，其他视为未知

[environments.staging.probes.api]
argv = ["deployctl", "revision", "api"]   # 不经过 shell；凭据留在这个工具自己的配置里
commit = "rev-([0-9a-f]{7,40})"            # 可选；有分组时取第一组。默认要求整段输出就是一个提交号
```

```bash
dyro env push staging --line web-redesign --by lead --yes
dyro env probe staging
```

- `env push` 只推本线持有的仓库，`--repos` 可以再缩小范围。没有独立 worktree 的仓库不能推送：用 `--repos` 指定时直接拒绝，默认选择时列在"未推送"里。推送的是开发线分支的 tip，不会强推：远端分支和本线历史分叉时推送会被拒绝，需要先手动处理远端分支。推送成功后记下"推送版本"，`env status` 会显示；同一条线续登记租约时保留这个版本。
- `env probe` 是只读的。它逐个运行 `argv`，从输出里取出提交号，和推送版本（没推送过就用登记版本）比较。结果分为：一致、不一致、读不到、未登记过、未配置探测。
- 命令输出原文可能含敏感信息，Dyro 不显示也不保存，只报告取到的提交号。排查问题时，请自己手动运行那条命令。
- 每条探测命令最多运行 90 秒，标准输出最多读取 64 KiB，标准错误直接丢弃。命令在独立的进程组里运行，结束或超时后整组终止，所以不要让探测命令在后台留下需要继续运行的进程。
- 推送和读回之间隔着部署流水线：刚推送完就读回，多半还是旧版本。配置了 `deploying` 时，读回结果会注明环境正在部署。

推送检查只在新版 Dyro 里生效。同一工作区里如果还有旧版客户端，它们看不到 `[environments]`，推送时会直接跳过检查。

记录有体积上限（每个文件 4 MiB），超过后会拒绝继续写入。身份类字段（登记人、批准人、窗口名）不能含路径或网址。
