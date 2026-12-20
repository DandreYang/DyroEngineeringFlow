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

`claim` 记下的"登记版本"，是开发线在登记那一刻的分支 tip，不是环境里实际在跑的版本：登记之后又提交了新内容再推送，这里不会更新。同一条线再登记一次，就刷新版本和期限。读回环境里的实际版本还没有实现。

租约释放或过期后，仓库可以被别人登记；但环境里仍然是最后推送的那个版本，所以混用检查认的是最后登记的线。

推送检查只在新版 Dyro 里生效。同一工作区里如果还有旧版客户端，它们看不到 `[environments]`，推送时会直接跳过检查。

记录有体积上限（每个文件 4 MiB），超过后会拒绝继续写入。身份类字段（登记人、批准人、窗口名）不能含路径或网址。
