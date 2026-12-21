# Changelog

## 0.7.23 - 2026-12-21

- `dyro env claim` 新增可选参数 `--ref <仓库>=<分支或提交>`：部署的是热修分支等非开发线分支时，按它登记版本，`env probe` 不再误报不一致。不写时行为不变。

## 0.7.22 - 2026-12-20

- 新增 `dyro env push`：环境配置了 `push_branch`（如 `deploy/{line}`）时，把开发线持有的仓库推到该分支来触发部署，并记下推送版本。只推本线持有的仓库，不强推，不改开发线自己的上游和远端锚点。
- 新增 `dyro env probe`：只读。运行 `[environments.<id>.probes.<仓库>]` 配置的命令，从输出中取出提交号，和推送版本（或登记版本）比较。命令输出原文不显示也不保存。可选的 `deploying` 命令用来标记环境正在部署。
- `env status` 显示推送版本；同一条线续登记时保留推送版本；`env claim` 的混用提示改为认最后推送的版本。
- 修复：`env claim --take-over` 现在要先拿到相关仓库的锁才写入，会等正在进行的 Dyro 推送结束。此前推送已经通过租约检查、尚未完成时，别的线可以接管同一个仓库，结果两条线都以为自己持有它。
- 新的 `push` 记录与 0.7.21 兼容：`repos` 仍是列表，提交号放在新字段 `commits` 里，0.7.21 客户端读取同一份日志不会报错。

## 0.7.21 - 2026-12-20

对使用者的影响：新增两组可选命令。没有用到的工作区行为不变。旧版客户端读到新的 `coord` 事件时会把它显示成已隐藏的事件，不会报错。

- 新增 `dyro coord`：工作区级协调记录，存在 `.dyro/coord/`，只追加不修改，改错用 `void` 作废。
  - `coord set/show`：登记和查看当前协调人，换人只改这一处。`show --line <线>` 是开工必读：本线待定事项、最近裁决、本周余额、共享环境由谁持有。
  - `coord ask/decide/decisions`：登记待用户定的事，以及用户的裁决。逐字原话、说话的窗口、记录人的理解分开存。`--prod` 标记生产动作批准。
  - `coord quota/spend/settle/balance`：每周（周一到周日）的额度、每一笔花费和余额。超出余额或没有额度时拒绝登记。
  - `coord brief`：汇总素材，包括新裁决、待定事项（急的在前）、额度、花费和交付记录。
  - Dyro 只记录声明，不验证身份，也拦不住不经过 Dyro 的花费。
- 新增 `dyro env status/claim/release`：共享环境租约，在 `dyro.toml` 的 `[environments.<id>]` 里声明仓库和触发分支（fnmatch）。
  - `claim` 会拒绝别的线仍在期限内的仓库，除非加 `--take-over`。
  - 没换的仓库停在别的线的版本时也会拒绝，除非加 `--accept-mixed`。
  - 填了测试配置改动，就必须填回滚办法。
- `line push`、`line merge --push`、`line sync --push`、跨线合并的 `--push`、`task merge --push` 推送会触发部署的分支时，开发线必须持有对应仓库的租约，否则在任何推送之前拒绝。普通 `git push` 和旧版 Dyro 客户端不受这项检查约束。
- `dyro.toml` 新增可选的 `[coord] timezone`（IANA 时区名）。多个会话跨时区记账时用它统一按哪一周计算。

## 0.7.20 - 2026-11-25

对使用者的影响：失败或不再继续的任务不再永久挡住开发线退役；子线可以改挂父线；退役能自动存档脏改动和线根目录资料，并删掉退役后的空目录。**行为变化**：`dyro task close` 关闭 failed 任务时，worktree 有未提交改动会被拒绝（之前直接丢弃），需要加 `--archive-to <目录>`。新增的任务状态 `abandoned` 写入后，旧版客户端读到会报状态非法，同一工作区的客户端需要一起升级。

- 新增任务终态 `abandoned` 与 `dyro task abandon <id> --reason <原因>`：只能从 failed 或 backlog 进入，原因写入 ledger；`dyro task status <id> abandoned` 会被拒绝，以免漏记原因。abandoned 和 done 一样不再阻止 `line retire`，线退役后这些任务仍可读取；`dyro start` 菜单不再列出 abandoned 任务和已经 close 的任务；目标（Objective）里有 abandoned 任务时，会像 failed 一样提示需要人处理。
- `dyro line retire` 在本线还有任务 worktree 时拒绝退役，并提示先 `dyro task close`：线退役后 `task close` 找不到这条线，任务里的改动就没法再走存档和保全流程。
- 新增 `dyro line reparent <线> --parent <其他线> | --detach`：只改清单里的父线，分支、基线和 worktree 不动。新父线必须包含本线的全部仓库，且不能成环；写入 `reparent` 事件。
- `dyro line retire` 新增 `--archive-to <目录>`：退役前把各仓的未提交改动（`changes.patch` 和未跟踪文件）以及线根目录里的非仓库条目移到 `<目录>/<线>/`。补丁不受用户 diff 配置（外部 diff、textconv、颜色）影响，写入前会核对能否反向应用，完整写好后才清理原改动；遇到未跟踪的嵌套仓库直接拒绝。不能与 `--recover` 同用。`--dry-run` 会列出有脏改动的仓和这些条目。退役完成后，如果线根目录只剩 Dyro 生成且未改过的 AGENTS.md/CLAUDE.md 和空目录，就整个删掉；还有其他条目时保留，并在输出里列出。
- `dyro line retire` 判断"本线已集成"时，不再只看父线或线的基点：依次检查父线、命名基线、`policy.default_base`、`origin/main`、`origin/master`、`origin/release`，任一包含本线 HEAD 即可。基线是固定提交 SHA 时不再拿它当目标（HEAD 不可能被自己的起点包含）。未集成时，提示写明 HEAD、已检查的目标，以及本地 `origin/<分支>` 跟踪 ref 是否与 HEAD 一致。
- `dyro task close` 可关闭 abandoned 任务。关闭 failed/abandoned 任务时，未合入的任务分支 tip 会先保全为 `refs/dyro/closed/<任务>/<sha>` 再删分支；有未提交改动时需要 `--archive-to <目录>`，改动存到 `<目录>/<任务>/<仓>/`。

## 0.7.19 - 2026-11-15

对使用者的影响：修复 `line merge` / `line sync` / `task merge` 的 `--push` 在 `push.default=upstream` 且分支上游指向别的远端分支时，会把合并结果推到那个分支（例如 `main`）的问题；新增 `dyro line add-repo`、`dyro line push` 与 `line merge --abort`。推送说明有改动，已 seed 的工作区升级后运行一次 `dyro host seed --force`。

- 新增 `dyro line merge --abort` 与 `dyro line merge-into-base --abort`：放弃未完成的合并操作，清理遗留 `MERGE_HEAD`，并在未推送时用 `reset --keep` 撤回本地合并提交。`--recover` 仍只对账、不改 Git；遇到未确认的回滚意图时，不再把该仓记成合并成功。
- 新增 `dyro line add-repo`：把一个已经登记的仓库加入现有开发线。已有子线保持不变；子线只能加入父线里已经有的仓库。
- 新增 `dyro line push`：把开发线分支推到 origin 并设置上游。只推已提交内容，需 `policy.allow_push`；`anchor-reference` 仓库会跳过。推送说明（`next` 的 `push_note`、工作区和开发线说明、控制面技能）同步提到这条命令；已 seed 的工作区 doctor 会报模板不一致，运行一次 `dyro host seed --force` 即可。
- 修复 `dyro line create` / `dyro line spawn` 中途失败回滚时留下本次新建分支的问题：之前用另一个基线重试会静默复用旧分支；现在回滚会删除本次新建的分支，原本就有的分支保持不动。
- 修复 `line merge` / `line sync` / `task merge` 的 `--push`：推送前钉住分支 tip，用显式 refspec `git push origin <tip>:refs/heads/<branch>` 推送，并把远端锚点记成恰好这个 SHA。此前在 `push.default=upstream` 且分支上游指向别的远端分支时，会把合并结果推到那个分支上（例如 `main`）；推送后工作区被切走时，锚点也可能和实际推送的提交不一致。`--recover` 打印的手动推送命令、建线后的发布提示和推送说明也不再给出裸的 `git push origin <分支>`。

## 0.7.18 - 2026-11-14

对使用者的影响：修复 0.7.17 中 `dyro line merge --into --push` 不写远端锚点、推送前就报完成的问题；macOS 上工作区或主目录位于 `/var`、`/tmp` 下时不再误报不安全文件或清单过期。

- 修复 macOS 上工作区、主目录或临时目录位于 `/var/...`、`/tmp/...` 时，读取集成清单报 `UNSAFE_FILE` 的问题：受信任的系统别名 `/tmp`、`/var` 统一按 `/private` 写法处理，其他符号链接仍被拒绝。
- 修复 `dyro line merge --into --push` 提前报完成和漏记远端锚点的问题；逐仓记录推送结果，失败可重试，中断后可对账并提示手动重推。0.7.17 已完成的操作不会补修；请重跑同一条 `dyro line merge <child> --into <parent> --push`，再次推送并记录锚点。
- `dyro dispatch backends` 在 Grok CLI 只配置了 API key、`grok models` 未打印会话登录句时，也会识别为已认证；CLI 明确表示未登录时仍视为未认证。
- 修复 macOS 上 `/tmp` 与 `/private/tmp`（以及 `/var` 与 `/private/var`）路径写法不一致时，技能清单被误判过期、进程内状态锁重入死锁，以及蓝图加入与全局主目录路径对不齐的问题；旧版清单中的原写法仍可识别。

## 0.7.17 - 2026-11-14

对使用者的影响：开发线可以退役、可以在兄弟线之间合并、可以合回基线，多仓操作中断后能查明每个仓的状态；`dyro next` 认得当前所在的开发线；`dyro dispatch` 失败不再显示为成功。**兼容性注意**：成功执行带 `--push` 的 `line merge`、`line sync` 或 `task merge` 后，目标线清单升级为 schema 4（新增 `[remote_anchors]`）。0.7.16 及更早版本无法解析 schema 4 清单；由于它会扫描全部清单，同一工作区里其他开发线的 `status`、`next`、`line merge` 等命令也会失败。访问同一工作区的所有客户端须一起升级，不承诺降级兼容。新版读取旧清单不迁移、不改文件。

- 新增 `dyro line retire <LINE>`：逐仓保全 `refs/dyro/retired/<line>/<repo>`、移除工作区（不使用 `--force`）、按所有权条件删除本地分支，全部仓完成后归档为墓碑并写事件。支持 `--dry-run`、`--keep-branch`、`--force`、`--integration-ref`、`--missing-ok`、`--recover`。退役线 ID 永不复用，其家族频道只读，线锁文件保留。
- 新增 `dyro line merge <TARGET> --from <SOURCE>` 与 `dyro line merge-into-base <LINE>`；`--into` 改走同一套带操作日志的流程。源仓多于目标仓时结果标为 `partial` 并默认非 0 退出（`--from` 可用 `--allow-partial`）；源已包含时记为 `already_included`。
- 多仓操作写 `.dyro/ops/<op_id>.json` 日志：逐仓先记意图再记结果，冻结原命令选项。中断后：`line retire --recover` 只向前继续；`line merge --recover` 只核对并报告、不改 Git，仍有状态不明的仓时退出码为 2。存在未结束的操作时，同一线上的 merge、sync、task merge、retire 会被拒绝。不承诺跨仓原子。
- 新增身份锁与按仓库的物理锁，覆盖所有改 Git 的入口，锁内重检。
- `dyro start` 与打开工作区不再被其他开发线的 doctor 故障挡住；仍阻断目标线、外部、仓库与观察超时类故障。
- `dyro next` 识别当前所在的开发线，统一推送口径；doctor 报告覆盖层模板漂移。
- `dyro review verify` 遵守外部执行模式、只核验有改动的仓；本地 dry-run 不再伪造通过。doctor 汇报技能分身异常并显示外部占用目标。
- 新增 Gemini/agy、Qoder、Factory、Trae、Trae CLI、Kiro 技能宿主。
- `dyro dispatch`：失败不再显示为成功；补齐超时、多段行号与各工具适配；Cursor 可用 CLI 自带登录，修改任务需同时打开 `allow_user_home_provider` 与 `allow_unconfined_provider`。

## 0.7.16 - 2026-09-13

对使用者的影响：新增开发线增量审查靶区提取与本地门禁核验（`dyro review verify` 与 `dyro review pack`），大幅降低多仓协同中代码审查与 LLM 交互的 Token 消耗与注意力稀释。

- 新增 `dyro review verify --line <LINE>`：一键自动化运行指定开发线各挂载仓的本地静态门禁，0 Token 拦截编译错误、类型错误与语法测试报错。
- 新增 `dyro review pack --line <LINE> [--scope contracts|all|summary] [--out <PATH>]`：自动提取跨仓增量 Diff，自动识别高危 Schema/DTO/API 契约文件并建立索引；支持 `--scope contracts`（仅提取核心契约Diff，默认）、`--scope all`（全量Diff带防膨胀截断）与 `--scope summary`（仅改动索引总览），将输入 Token 压缩 90% 以上。

## 0.7.15 - 2026-09-12

对使用者的影响：`dyro dispatch` 的异步运行不再因为并发读取运行状态而
偶发失败。

- `dyro dispatch` runs no longer fail intermittently with exit code 2 and
  `run state path changed while opening: run-<id>`. `RunStore.load` opened
  the run-state file, then re-checked that the path still named the same
  inode. Updates are published with `os.replace`, and reads are not taken
  under the write lock, so an async worker publishing a legitimate update
  between the reader's `open` and its re-check failed that check exactly
  the way a swapped path does. The read now re-opens a bounded number of
  times; a path that is still changing after every attempt is refused as
  before. No safety property was relaxed: `O_NOFOLLOW` applies on every
  attempt, `fstat` still enforces regular-file and size limits, symlinks
  are still refused, and reads still come only from the opened descriptor.
  A file swapped for a symlink now reports the more precise `run state is
  a symbolic link`.
- `dyro` no longer imports the console subsystem at startup. `cli.py` pulled
  in `console.launcher` (and inspection/events/overview behind it) at module
  scope although only `dyro console` uses it; it is now imported inside that
  command, as `home.py` already did. Worth about 20ms of a ~250ms import.

## 0.7.14 - 2026-09-11

对使用者的影响：`dyro doctor`、首页菜单、`dyro next` / `dyro status` 以及
开发线准入检查在多仓库、多开发线的工作区上明显变快，诊断结论不变。

- `doctor` observes each repository in two batched Git reads instead of
  walking every (line, repository) pair one subprocess at a time.
  `git worktree list --porcelain` returns the path, HEAD, and branch of
  every worktree at once — appearing in that list is itself the proof
  that a worktree shares the anchor's Git common directory, so the
  paired `rev-parse --git-common-dir` probes are gone. A single
  `git for-each-ref refs/heads refs/remotes/origin` returns each local
  branch's upstream and each ref's object id, replacing the per-line
  `show-ref`, `rev-parse origin/<branch>`, and `rev-parse @{upstream}`
  calls. A worktree missing from the anchor's list still falls back to
  the previous single probe, so `missing worktree` and `unexpected Git
  common-dir` remain distinguishable. Findings, their wording, and their
  order are unchanged; `ReadBudget` byte accounting and the observation
  deadline still apply, now charged per repository rather than per line.
  A five-repository, thirteen-line workspace drops from 399 Git
  subprocesses and 5.61s to 16 subprocesses and 0.30s.

## 0.7.13 - 2026-09-01

对使用者的影响：未 push 的开发线不再把 `dyro next` / `dyro start`
卡成 needs_repair；doctor 只 WARN 缺 `origin/<branch>`。`line spawn`
从父线本地 HEAD 起，不再跟过期远端。`task create` 可多仓、默认本机
adapter，并把 Profile `verify` 写成门禁。`task review` 拒绝时非零退出。
`--dry-run host compile` / `proof export` 不再落盘；本地 Profile 的
`task gates --dry-run` 会真跑门禁，外部 Profile 则拒绝在本机执行。
`task merge --dry-run` 会探测冲突并 abort。新增 `task close`。

- Missing `origin/<line.branch>` is a doctor WARN, not FAIL. Dyro still
  does not push; `line create` prints the `git push -u` command to run
  yourself. `dyro next` / `dyro start` stay ready when that is the only
  gap. `line spawn` uses the parent line's local branch, not a stale
  `origin/<parent.branch>`.
- `task create --repository` may be repeated. New tasks copy Profile
  `repositories.*.verify` into `[[gates]]`, default executor/reviewer to
  the first configured adapter, require the line worktree to sit on
  `line.branch` before releasing a dependency, rotate `events.jsonl`
  instead of failing at 2 MiB, keep status writes if event append fails,
  and discard a leftover `receipt.md` at the start of each run.
- `--dry-run` no longer writes host projections, proof zip files, or a
  fake merged task. Gate dry-run executes the gate argv on a local
  Profile; an external Profile refuses to run argv on the operator host.
  `task review` exits non-zero on reject, including a binding mismatch,
  without treating that reject as an uncertain supervised action.
  `task close` removes the task worktree and `task/<id>` branch after
  done/failed: symlink mounts are refused, done close requires a clean
  tree already merged into `line.branch`, and failed close force-removes
  a dirty tree. Empty-`verify` multi-repo tasks get unique
  `diff-check-<repo>` gate names. Overlay event readers stitch
  `events.jsonl.<seq>` archives when the current file is missing and
  ignore non-seq suffixes such as `.bak`. A failed event append still
  writes task status, and marks overlay events incomplete via
  `.dyro/events.gap`. `task loop` / `task daemon` exit non-zero when a
  review or run returns `failed`. Merge `--dry-run --push` actually runs
  `git push --dry-run` and says so. Dispatch Skill no longer cites a
  nonexistent `--mode` flag.

## 0.7.12 - 2026-08-23

- Fix `dyro update` for uv-managed installs that were pinned with an exact
  specifier. `uv tool install dyro==0.7.11 --force` writes
  `specifier = "==0.7.11"` into the tool receipt, so
  `uv tool upgrade … dyro==0.7.12` is unsatisfiable. The uv-tool plan now
  runs `uv tool install --force --default-index https://pypi.org/simple
  --no-config dyro==<version>` so the pin is replaced. Official PyPI and
  `--no-config` stay required; pipx, pip, and uv-pip paths are unchanged.
  If you already installed with `uv tool install dyro==…`, recover with
  the same planner-safe command as `build_update_plan` (official simple
  index plus `--no-config`), not bare
  `uv tool install dyro==0.7.12 --force` alone:
  `uv tool install --force --default-index https://pypi.org/simple
  --no-config dyro==0.7.12`. After that, `dyro update` works. If hosted
  slash mirrors still serve the old line-family text, run
  `dyro integration sync` (or a skill refresh) so they pick up asset
  version 2.
- `/dyro-line-family` still preflights with unchanged doctor blocking-FAIL
  rules (`status` dirty=0, `line list`, matching `--dry-run`). When the
  user asked to spawn / merge / sync (slash or harness; the mutation is
  the ask) and preflight passes, the agent must run the matching
  `line spawn|merge|sync --yes` in the same turn. It still never invents
  `--push` and must not git merge / switch by hand. Preflight-only
  remains when the user asked only for preflight or dry-run, or ran
  `dyro --dry-run line …` themselves. CLI `--dry-run` is unchanged. On
  apply success, report what ran. On preflight fail, `User action` is
  still only `doctor` or the failed dry-run. Preflight appears before
  Apply, and `--yes` is illegal until all four preflight steps pass.
  If `/dyro-line-family` already completed that preflight this turn for
  an explicit mutation ask, `dyro-control-plane` / `dyro-executor` must
  not block the matching `line … --yes`; line-family is the writer.
  Default forbid stays when line-family is not the active ask.

## 0.7.11 - 2026-08-23

- Resolve `--workspace` aliases case-insensitively when exactly one
  registered name folds to the same key, and keep that canonical spelling
  in outputs. Two registered aliases that differ only by case fail closed
  with the colliding names listed; a total miss still suggests nearby
  names. Implicit JSON resolve does not stamp a `--workspace` selector.
  `workspace default` / `workspace remove` plan and apply share that
  policy; remove can still target each exact registered name when twins
  collide. Bridge workspace list loads each row by stored root so a
  fold-twin does not mark the other stale. Implicit `next` and ready
  briefing never advertise a `--workspace` selector that would
  fail-close; they use `--root` instead. Implicit and `--root` next /
  briefing / repair also refuse a unique fold of the current profile
  name when that selector would resolve to a different registered root;
  those ads use `--root` for the current workspace. `console` plan and
  apply share that resolve (canonical on a unique fold; fail-closed on
  twins). Console overview recommendations omit a colliding or
  cross-root `--workspace` ad. The operator copy path does not invent
  `--workspace … doctor` when that field is blank.
- JSON `doctor` / `status` / `next` no longer share a flat 5s observation
  deadline with Bridge. Those commands start at the documented 45s ceiling
  (not 5s) so a ~50+ worktree workspace that the text path finishes in ~7s
  cannot bare-`DEADLINE_EXCEEDED` at ~5.3s. Locked Mac baseline: five
  consecutive JSON `status` walls at 5.35–5.41s are 0/5 on the 5s
  protocol budget and must be 5/5 success (or structured partial that
  still returns completed FAILs), never a bare `DEADLINE_EXCEEDED`. A
  default 5s `ReadBudget` passed into `doctor()` / `status_rows()` still
  grows by 0.4s per extra git scope, capped at 45s. Isolated Console
  overview still calls unbounded `doctor()`; inspect workers still use
  3s/6s process kills and do not attach this budget. If the ceiling is
  hit, the JSON `kind` stays `doctor` / `workspace_status` / `next_step`
  with `partial: true`, `code: DEADLINE_EXCEEDED`, and completed FAIL
  findings or rows; leftover timeout reuses that stash and keeps a
  non-empty `doctor` repair command. JSON `status` deadline partial
  exits 2, same as `doctor`. It is not a bare `kind=error` with
  `command`. `next` stays `needs_repair` (never ready on FAIL).
  A post-doctor briefing-only ceiling still keeps `kind: next_step`
  with `partial: true` and `code: DEADLINE_EXCEEDED` plus unread
  `briefing` (not leftover doctor repair) and exits 2; it is not a
  complete ready observation.
- `dyro start` no longer prints unscoped `dyro bootstrap --yes` when
  doctor has FAIL. If bootstrap can clone the missing remotes, the ad
  uses the same root-safe selector as `next` / briefing (`--workspace`
  only when it stays on this root; otherwise `--root <current>`). Bare
  `dyro bootstrap --yes` is never advertised when that command would
  resolve to a different registry default.
- Attach first-party Skill avatars to OpenCode and Hermes when those host
  homes already exist (`~/.config/opencode/skills/<skill>`,
  `~/.hermes/skills/<skill>`). Detection stays fail-closed: absent default
  homes stay silent, and Dyro does not create host homes — including when
  `host_homes` or host env vars (`OPENCODE_CONFIG_DIR`, `HERMES_HOME`,
  `PI_CODING_AGENT_DIR`, and the other host overrides) point at a path that
  is not already a real directory. Missing override homes are skipped
  (isolated-mirror-only if no host remains). Symlink path components stay
  fail-closed. Pi (`PI_CODING_AGENT_DIR`, `~/.pi/agent`) still uses the
  same existing-home rule.
- `dyro start` now refuses the same way `dyro next` does when doctor has
  any FAIL, including missing-origin-only. The 0.7.10 note that start
  treated missing-origin as non-blocking is no longer the live contract.
  Setup, join, and `dyro open` / home create-and-open
  (`existing_line_workspace`) skip only the constructed missing-origin
  shape so a just-created SHA-pinned local-only line can be created and
  opened. Every other doctor FAIL — including workspace-level
  `FAIL external Profile requires …` — blocks open.
- `is_missing_origin_finding` parses the doctor FAIL shape
  (`FAIL <kind>:<id>/<repo>: missing origin/<branch>`) instead of a
  substring, so a path that embeds `: missing origin/...` is not classified
  as missing-origin and still blocks start.
- Redact a non-fictional product-line token from the public 2026-08-19
  slash-review record. Public docs keep fictional placeholders.

## 0.7.10 - 2026-08-21

- `dyro next` no longer reports `ready` when doctor has FAIL findings,
  including missing-origin-only. JSON `state` is `needs_repair`,
  `commands` includes scoped `doctor` (a read; `mutation_available`
  stays false), and the human path prints the FAILs instead of
  「工作区已就绪」。`dyro start` still treats missing-origin as
  non-blocking. Isolated Console uses the same `next.commands` source
  instead of an empty loader, so a FAIL workspace is not stuck with
  empty commands while production is not.
- Console operator surface: treat doctor FAIL findings as something the
  page must show even when `next` reports ready with empty commands.
  Overview heading and 现在需要你 surface those FAILs; the primary copy
  command is `doctor` (or another allowlisted next command), never a
  bare `dyro --workspace <alias>`.
- Console tabs `#w/<alias>/family|events|channel` show only that pane.
  Refresh re-fetches the overview and any open workspace so captured-at
  moves. Spawn/merge/sync copy no longer invents `<parent>_new`.
- `dyro console --no-open` flushes the one-time URL. A missing or
  expired bootstrap paints the door on the command-center heading
  and primary (not only session-status) and tells the operator to
  run `dyro console` again. Empty twin/inventory copy is one honest
  sentence; line badges do not paint 未检查 when a FAIL finding
  exists for that line.
- Unscoped `dyro console` no longer lets vanished registry rows
  (missing roots, including dead `/tmp/dyro-test-*` aliases) win
  现在需要你 or the primary CTA. Those cards fold under 读不到.
  Inspection timeout is not painted as “project gone”: missing-root
  and read-timeout get different copy and sort below a healthy
  default workspace. Family picker defaults to root parents plus the
  focused parent. An overlay with lines but no Task/Objective says
  so in one sentence instead of only “没有目标”.

## 0.7.9 - 2026-08-21

- Console P4: workspace detail now projects a read-only operator twin after
  the existing inventory and before the family / events / channel panes.
  Plan swimlanes come from existing Objectives plus `objective_wave` events;
  milestone badges stay `incomplete | complete | repair_required`; task
  phases reuse the existing state machine; 谁在跑 shows executor, latest
  `dispatch` facts, and whether a `board` event landed. The latest ledger
  line is a single redacted human-visible row. Missing wave / dispatch /
  board / ledger fail closed. Swimlanes do not invent Objectives. 谁在跑
  does not claim a board landed unless a matching `board` event exists for
  that task.   Live ingest does not replay an events prefix over the GET
  snapshot: `projected_seq` from that GET is the live floor, a
  truncated overlay sets `overlay_complete` false, and a workspace
  GET that cannot load overlay config returns an empty twin with
  `overlay_complete` false so a prefix page cannot invent 谁在跑 or
  会审已落下. 阶段 / 谁在跑 / 会审 stay with the projection.
  Hash stays `#w/<alias>` and
  `#w/<alias>/family|events|channel`. No new mutation API.
- Console UI: restyle the local page as a one-level family patchbay. The
  family graph is the signature instrument (parent in camera focus; edges
  light on merge/sync). Workspace detail is a room: bay first, twin as
  the now-reading, inventory and proofs recede. Overview stays a strip,
  not a dump. System fonts only. No third-party script, font, chart, or
  player.

## 0.7.8 - 2026-08-20

- Tighten the internal `dyro-board` Record protocol: declare a
  production-line baseline (not `master`/`main`), close prior P0/P1 as
  `已闭环` / `未闭环` / `须人工核` (or `已检索·无先前会审` when none),
  re-check seat claims, start the wait window at first dispatch, let a
  prior-board directory win over a conflicting repo convention, and
  record the full test command plus whether a pipeline/redirect hid the
  exit code. Pins lock those polarities. The `/dyro-review-board`
  wrapper still follows that file only and refuses same-turn delivery.
- Hide the internal `dyro-board` protocol from slash / `$` skill pickers.
  `/dyro-review-board` is the only human-facing 会审 command. The protocol
  asset still installs as a non-invocable companion of `review-board` (and
  with the board seat). `dyro integration install board` is a legacy id for
  that same surface plus protocol; `dyro integration status board` still
  inspects the protocol. The wrapper still refuses same-turn commit, push,
  merge, or publish.
- Add design `docs/designs/console-v2-live-family-signals.md` for live
  events, one-level line families, and overlay family signals. It extends
  the local Web Console and ADR 0005; it does not replace them.
- Console P1: append-only `.dyro/events.jsonl`, project line `parent`,
  one-level family graph, and an SSE event stream with `after=` resume.
  Hidden tabs pause; SSE failure falls back to the existing 5s poll.
  Workspace detail shows the family tree and live event panes. Copy
  buttons emit dry-run CLI only. Family badges do not claim
  cleanliness or origin binding. Event `facts` stay IDs, enums, counts,
  short hashes, or reason codes. HMAC `after=` binds a row digest so a
  replaced same-seq row is `EVENT_CURSOR_INVALID`.
- Console P2: overlay family channel at
  `.dyro/families/<parent>/channel.jsonl` plus `acks.json`, dual-written
  with a `signal` event under the same lock. CLI `line post` / `inbox` /
  `ack` stay under `dyro line`. `next --format json` adds read-only
  `family_unacked` and never emits `line post` or `line ack --yes`.
  Console channel pane shows full family history; the browser POST
  accepts only `decision` / `contract` / `ack` as `operator`. Artifact
  bytes stay closed (P3). `/dyro-line-family` still does not post.
  CLI `--to operator` uses the same default family as a broadcast
  (`parent` or sender), not `F(sender)`. Channel pairing and ack treat
  `msg_N` as per-family; HTTP ack is bound to the URL family, and CLI
  `line ack` fail-closes when the same id exists in more than one family.
- Console P3: overlay artifact rail on the existing workspace-detail
  channel/event panes. Authority is
  `.dyro/families/<parent>/artifacts.jsonl` plus jailed
  `artifacts/<id>` bytes. Images are same-origin bearer `fetch` then
  `blob:` URLs (`img-src 'self' blob:`). Video is a card with a
  copyable `--dry-run` open command; no `<video>` and no `media-src`.
  Artifact HTTP is GET only. Inspection worker stays read-only and
  cannot write artifacts. Planted path, URL, or credential titles are
  blanked on read; artifact ids reject a `..` substring. Unpaired
  channel logs are no longer hidden as unread 0; `msg_N` page keys
  stay `(family, id)`.
- User slash Skill `dyro-line-family` (`/dyro-line-family`) preflights
  `line spawn` / `line merge` / `line sync` and prints one `--yes` command
  for the human. It does not execute the mutation, invent `--push`, or
  merge a line into git `main` / release / PyPI. Install via
  `dyro integration install line-family`; it does not auto-load.
  `/dyro-task-merge` stays task → owning line and points line-family
  ops at this slash. Control-plane, executor, and 会审 refuse those
  mutations in the same turn. A doctor FAIL that is only missing
  `origin/<line.branch>` does not stop preflight; other FAILs still
  do. `--dry-run` remains the real gate.
- Line manifests may declare an optional `parent` line id (schema 3). Schema 1
  and 2 files still parse; the writer emits schema 3 only when `parent` is set.
  `base` remains a Git ref.
- `dyro line spawn <parent> <child>` creates a durable child line (not a task)
  from a parent, inheriting repositories (optional `--repos` subset). The child
  binds like `line create` and does not fetch, push, or track the parent branch.
- `dyro line merge <child> --into <parent>` merges the child into its direct
  parent across the child's repos (`--no-ff`, locked, dry-runnable). One repo
  failure rolls back already-merged repos. `--push` still requires
  `policy.allow_push`.
- `dyro line sync <child>` merges the parent into the child the same way.
  `line list` / `status` show the parent id when set.
- New `setup` / `join` / `init` workspaces get thin overlay-root `AGENTS.md`
  and `CLAUDE.md` (same body). They point at host-compiled SKILL.md and
  `dyro next`; they are not the gate. Installing or upgrading Dyro does not
  rewrite existing workspaces. `dyro doctor` WARNs when both files are
  missing; `dyro host seed` creates missing files only (`--force` overwrites).
- `line spawn` / `create` write overlay personas at `versions/<line>/` (not
  inside product Git worktrees). Must-track `origin/<line.branch>`.
- `status` no longer appends a phantom MISSING row after every line; a missing
  worktree is reported on that repo only. `dyro line spawn|merge|sync` and
  `dyro host seed` accept `--dry-run` after the verb, not only the global flag.

## 0.7.7 - 2026-08-20

- Linked-worktree lines bind to `origin/<line.branch>` when that remote-tracking
  ref exists, and never auto-track the parent when starting a local-only line.
  `doctor` fails a missing `origin/feat/<line>` (not delivery-ready).
  `setup` / `start` / `next` stay locally ready when every FAIL is that
  missing-origin finding and disclose it; other FAILs still block.
- `doctor` fails a line whose `@{upstream}` is not `origin/<line.branch>` even
  when HEAD still equals that remote SHA. Join completion ignores only
  missing-origin FAILs so SHA-pinned blueprints can finish before
  `origin/<line.branch>` exists.
- `--workspace` path values tell you to use `--root` instead of looking like a
  missing workspace. Unknown aliases stay case-sensitive and suggest the closest
  registered name.
- `status` and `next` disclose when `policy.allow_push` is false: Dyro 不会 push；
  ordinary `git push` still works.
- Supervised host apply fails closed until `dyro host compile` has run. Ordinary
  `dyro doctor` still treats host projections as optional.

## 0.7.6 - 2026-08-19

- First-party slash Skills `dyro-review-board` (会审 / 对抗审查) and
  `dyro-task-merge` (task → line preflight). They install via
  `dyro integration` and do not auto-load. Loading either is not merge,
  push, or publish. `dyro-board` remains the protocol id; the public
  label is 会审.

## 0.7.5 - 2026-08-18

- Optional `local-image-gen` sidecar discovery: `dyro doctor` reports PATH
  presence only, and `dyro image doctor` / `dyro image install` stay off the
  coding-tool catalog and Skill seats. Dyro still does not generate images.

## 0.7.4 - 2026-08-18

- First-party Skill seats now include `dyro-executor` and `dyro-board` beside
  the existing control-plane and dispatch Skills. Setup and an opted-in
  control plane install or sync the whole first batch. Each seat auto-loads
  from context; loading a seat is not consent to mutate. Opening a task
  prints the executor seat; opening a line prints the navigator seat.
  `dyro-reviewer` and personal skill directories stay out.

## 0.7.3 - 2026-08-18

- Console home no longer treats empty attention as idle. The overview
  says unread, workspace cards say "摘要未列出关注项", and zero-count
  attention chips are not marked success. Ready work still can say
  there is nothing that needs you on the spot.
- Bare `dyro` home prints the workspace alias, not the local root.
  Unhealthy `next` repair findings and commands stay path-free and
  use `--workspace`. Isolated Console no longer allowlists `task next`.
- CI wheel/sdist smoke now asserts `dyro.bridge` is absent, matching
  the publish gate.

## 0.7.2 - 2026-08-17

- `objective explain` and a ready `next` now lead with a three-line
  switch-tool briefing: human matter plus one path-free read command.
  A single live Objective makes `next` emit `tick` or `attention`
  directly. `next.commands` stays empty. Empty attention stays unread,
  not idle. This is not a cross-harness chat resume.
- Console home recommendations now match that follow-up: `tick` when
  ready, `attention` when the user must act. Empty attention still
  opens the workspace, not `task next`.
- Bare `dyro` / `dyro home` prints the same briefing above the tool
  menu so switching harnesses does not start by picking a chat. When
  that briefing exists, Enter defaults to "做下一步" and does not
  launch an editor. `dyro start` still opens a tool, but prints the
  briefing first.
- `objective tick` and `objective attention` text now open with the
  same heading and matter, then a closer without another "下一步".
  Machine SHA lines stay below. JSON envelopes are unchanged.
- Console workspace detail now projects already-captured lines, tasks, and
  objectives from the same summary snapshot. Overview polling stays
  count-only. Summary Proof and task integration stay `not_inspected`;
  `PROOF_DECAYED` stays on the independent inspect.
- Console overview now rolls up `task_status_counts` from readable
  workspaces only. Unreadable workspaces stay unknown and are not counted
  as zero.
- Console workspace detail now lists already-captured Objective attention
  in Chinese. Empty attention stays "摘要未列出关注项"; an unreadable
  workspace stays unknown. Summary still strips `PROOF_DECAYED`.
- Console home now leads with a "现在需要你" list and a human why for
  the next command. Workspace cards show the current matter instead of
  freshness jargon. Empty tools and empty attention still mean unread,
  not "nothing to do".
- Console `GET /api/v1/system` reads the cached update record only.
  `tools` stays empty and `tool_inspection=not_inspected`. The shell
  fetches it on start and manual refresh, not on the 5s overview poll.
  A broken cache is unread and path-free. Empty tools means unprobed,
  not "no tools".
- Console meta advertises `proofs`. The shell fetches
  `GET /api/v1/workspaces/{alias}/proofs` only when that capability is present.
- Overview summary cards now carry `proof_inspection=not_inspected`. Isolated
  inspection rejects an `inspected` summary so the two Proof entries cannot
  collapse.
- Independent Proof inspect stays in the exec worker so a hung git is reaped
  by the parent's process-group kill. Nested spawn is withdrawn: a successful
  worker exit must not leave inspect descendants. Timeout reports unread, not
  inspected.
- Console labels Proof kinds and statuses in Chinese. Overview cards no
  longer treat unread summary as workspace Proof state. `live` is kind-specific
  and is not merge clearance.
- `0.7.x` release gates ignore comment-only markers, refuse `0.8` / `0.9`
  feature numbers, and keep a later `1.0.0` identity tag on the same stranger
  contract. Wheel smoke now runs the stranger bundle check.
- Production `BudgetUsage` / `BudgetRequest` read `trusted_usage` from the
  executor Card. The default is untrusted. Proof still does not feed
  no-progress exhaustion.
- `proof list --line` includes `trigger_observation` from Objectives on that
  line and stays mutually exclusive with `--task` / `--objective`. `--task`
  still excludes triggers.
- Console inspection fails closed on Windows without starting a worker.
- `objective tick` and `objective plan` preview `decide_budget` for the
  selected wave. Automatic Objectives pass `automatic=True`; supervised
  apply stays `automatic=False`. Untrusted usage hard-stops only when
  `workspace.max_provider_usage` is set. Preview never reserves.
- `run_task_bound_dispatch` now requires the Capability plane on write and
  refuses a Card without `execute`. No Card remains the 0.6.9 second door.
- Console meta advertises `surfaces` (and keeps `capabilities` as an alias)
  so HTTP feature flags are not Capability Cards.
- Agent Bridge S1 contracts live in source as `dyro.bridge`. The default
  wheel still omits that package and does not grow `dyro-bridge` /
  `dyro-mcp` scripts.
- Agent Bridge S2/S3 source adapters resolve workspaces, emit path-free
  observations, and return non-executable Objective plans. Catalog marks
  those IDs `implemented_testable`. Authoritative Git observations stay
  unavailable. No transport entry point and no default-wheel package.
- Agent Bridge S4 source transport parses one bounded JSON request and
  emits one redacted response. Public exposure stays empty: hello and
  plans are `implemented_testable` only. No `dyro-bridge` script.
- Agent Bridge S5 source catalog promotes the seven Mandatory operations
  to `public_available` only on Linux. macOS/Windows public exposure
  stays empty. In-process zero-effect traps cover hello. Still no
  console script, wheel package, or CI gate.
- Agent Bridge S6 adds a source-only Skill and `python -m dyro.bridge`
  public process. The Skill is not an integration asset and is not
  installable. Default wheel and `dyro-bridge` / `dyro-mcp` scripts stay
  absent.
- Agent Bridge S7 / `dyro-mcp` stays out. Design status lines now match
  the `0.6.3` removal: published artifacts remain CLI + Skill, not Bridge
  or MCP.

## 0.7.1 - 2026-08-16

- Console opens an independent Proof inspect at
  `GET /api/v1/workspaces/{alias}/proofs`. Summary stays
  `proof_inspection=not_inspected` and does not evaluate Proofs.
- Derive `trigger_observation` from Objective trigger files using
  `next_probe_at` only. Expired probes are display-decayed and stay out of
  `progress_fingerprint` and merge kinds.
- Every `0.7.x` release gate now requires the inspect and trigger markers and
  still refuses to narrate the train as `1.0.0`.

## 0.7.0 - 2026-08-16

- First delivery-physics release: Proof objects, Capability Cards, the Host
  Compiler, and `verify-bundle`. This is not the published `0.6.9` Peer Wave
  train and is not `1.0.0`.
- A Card without `execute` refuses write dispatch, Peer Wave binding, and
  `task run`. PATH discovery is not a Card. A dispatch-ready provider without a
  Card remains the explicit second write door from 0.6.9.
- Core bound contracts no longer silently set `allow_unconfined_provider`.
- `merge_task` still refuses missing review or signoff files, but only a failed
  complete predicate is labeled `PROOF_DECAYED`.
- Console summary stays `proof_inspection=not_inspected`; `dyro objective
  attention` is the Proof-rebinding entry.

## 0.6.9 - 2026-08-15

- Make multi-harness writes a Core peer wave: each task worktree has one
  executor, overlapping slices share a `conflict_group`, and wave members are
  not live supervisors. Objective budgets now default to `max_parallel = 3`;
  when write-capable Providers are ready the effective wave size is
  `min(requested, ready_count)`. Empty `conflict_group` values warn in a
  parallel wave. `task.executor` can run a ready dispatch adapter inside the
  existing task worktree (Cursor edit stays fail-closed); scratch
  `dispatch run --mode edit` remains detached and patch-only. `objective tick`
  and `task daemon` preview idle-harness bindings and honor per-backend caps.

## 0.6.8 - 2026-08-15

- Fix Console inspection falsely timing out healthy workspaces by budgeting for
  isolated Python process startup. Unavailable or missing workspace counts now
  render as unknown instead of zero, and partial pages no longer claim that all
  projects are healthy.
- Add executable dispatch adapters for Cursor Agent, OpenCode, Grok, Hermes,
  Kimi, DeepSeek Harness (`dsh`), and Pi alongside Codex and Claude. Every
  adapter now has bounded process supervision, an explicit read/edit tool or
  sandbox policy, a backend-specific authentication probe, and a structured
  result decoder. Cursor dispatch intentionally requires `CURSOR_API_KEY` so
  it can run with an isolated home instead of loading user MCP processes;
  Cursor edit dispatch remains fail-closed until its sandbox process lifecycle
  can be proven. Provider credentials are scoped to the selected model, and
  successful-looking CLIs cannot leave closed-stdio descendants running.
  Hermes receives only projected task context: user rules, identity, memory,
  fallback providers, background review, and session persistence are disabled.
  Pi requires Node.js 22.19.0 or newer.
- Preserve a multi-harness panel board when one member fails instead of losing
  the other members' terminal results; deduplicate and cap explicit members,
  and let every ready integrated Provider participate in selection. Default
  panels remain a cost-bounded three-Provider sample; explicit `--members all`
  runs every ready Provider with at most four concurrent members.
- Add the separately managed `dyro-dispatch` Skill for explicit parallel,
  delegated, and independent-agent work. It installs through
  `dyro integration install dispatch`, keeps outbound Provider effects separate
  from the read-only control plane, and preserves all gate, signoff, merge, and
  push boundaries. A single setup opt-in now installs both first-party Skills;
  existing managed control-plane installs automatically gain Dispatch, and both
  stay synchronized across interactive launches and package updates.
- Add persistent Batch V1 orchestration for two to four heterogeneous roles:
  side-effect-free planning, digest-bound idempotent start, compact status,
  bounded partial-result recovery, and cooperative cancellation. Plans bind
  Provider choices, guarded context, timeouts, and edit HEAD; all members pass
  preflight before any Provider starts, at most one may edit, and cleanup that
  cannot be proven remains visible instead of being reported as cancelled.
  Workers revalidate planned context immediately before Provider use, and edit
  worktrees are pinned to the reviewed object ID.

## 0.6.7 - 2026-08-13

- Make bare `dyro update` check, confirm, and install (same path as
  `update now`). `update check` remains check-only; `--yes` skips the
  confirmation on both `update` and `update now`.

## 0.6.6 - 2026-08-13

- Launch any installed coding tool from `dyro start` / `open`, not only a
  Codex Profile adapter; `agent add --preset` now covers the catalogued
  launchable tools.
- Treat a healthy workspace as ready with no mutation: `next --format json`
  no longer hands Agents a `start --agent codex` command.
- Install the control-plane Skill avatar for Grok when `~/.grok` is present.
- Teach the packaged Skill to read `objective explain --format json`.

## 0.6.5 - 2026-08-13

- Expand the packaged `dyro-control-plane` Skill into a host-neutral,
  intent-routed read-only control surface for workspace health, lines, Change
  Sets, integrations, and Objective attention/graph/tick/plan observations.
- Add stable JSON views for `workspace list`, `status`, `doctor`, `next`,
  `line list`, `changeset list|verify`, `integration status`, and
  `objective list|status` while preserving existing text output by default.
- Make `objective list` and `objective status` strictly zero-write by refusing
  to recover an interrupted Objective transaction during observation.
- Run control-plane Git observations with `git --no-optional-locks` so status,
  doctor, and Change Set verification cannot refresh Git index metadata.
- Bind workspace-local `next --format json` handoffs to their resolved alias or
  absolute root, and only offer bootstrap when every failure is an absent
  repository with a configured remote.
- Return one stable JSON error envelope for machine-facing runtime failures and
  use deadline-, byte-, record-, and symlink-bounded reads for Profile, line,
  Change Set, integration, Objective, Task, evidence, and Git observations.
- Keep machine-facing Objective completion consistent with text views by
  checking Task integration evidence and Git ancestry inside the same budget;
  reject unsafe bootstrap targets before `next` can hand off a mutation.
- Minimize Agent-visible local metadata: workspace and Skill integration JSON
  and health diagnostics omit absolute paths by default, expose them only
  through explicit `--include-paths`, and let the Skill skip global discovery
  when an alias is already known.
- Let Enter confirm the already-previewed feature worktree plan while keeping
  `b` as the explicit route back to baseline selection.
- Exclude generated Python bytecode from source and wheel distributions, even
  when release tests imported packaged integration assets before the build.

## 0.6.4 - 2026-08-12

- Guide control-plane Skill install during interactive `dyro setup` (preview in
  the plan; apply only after confirmation; soft-fail if no host is ready).
- After a successful package update (`dyro update now` or patch auto-update),
  best-effort sync an already-managed Skill through the fresh `dyro` entry
  point (`dyro integration sync skill --yes`).
- On interactive `dyro` / `home` / `start` launches, automatically repair an
  outdated managed Skill; never first-install on startup.
- Make bare `dyro update` equivalent to `dyro update check` (common CLI
  ergonomics; `check` remains as an explicit alias).
- After a same-turn package auto-update Skill refresh, skip in-process startup
  Skill sync so stale in-memory assets cannot overwrite the fresh write.
- Pin post-update Skill sync to this install (`bin/dyro` beside the interpreter,
  else `python -m dyro`) instead of bare `PATH` lookup.
- Make setup Skill UX honest when no agent host is present (defer by default;
  completion reports install outcome).

## 0.6.3 - 2026-08-12

- Keep the shipping surface as CLI + Skill only. PyPI releases through 0.6.2
  never exposed `dyro-bridge` / `dyro-mcp` entry points or the optional `[mcp]`
  extra; those remain out of the wheel. Historical ADR/design/evidence docs stay
  in the repository as archive only. Upgraders from interim git builds that had
  those entry points should expect them to be absent after upgrading.
- Install the cross-platform Skill as a Dyro-owned **mirror** under
  `DYRO_HOME/skills/dyro-control-plane`, with per-host **avatars** (symlinks /
  Windows junctions) for detected agent homes (Codex, Claude, Agents, Cursor).
  After upgrading, preview then install with
  `dyro integration install skill --dry-run` / `dyro integration install skill --yes`
  (or the `codex` alias). The Skill uses read-only `dyro` CLI commands
  (`workspace list` / `status`, `objective list|status|plan`).
- Migrate legacy whole-directory Codex Skill installs to mirror+avatar on the
  next owned install, but only when the legacy target is a detected host avatar
  whose content matches the packaged Skill assets (fail closed otherwise).
- Let interactive line/hotfix repository picks accept list indices and/or
  repository IDs; when a token matches a repository ID exactly (including
  pure-numeric IDs), the ID wins over index interpretation.

## 0.6.2 - 2026-08-05

- Extend interactive `dyro setup` and Profile onboarding with a single,
  preview-first personal-preferences step: update checks, optional patch-only
  auto-updates, a locally detected coding-tool default, and Console project
  selection can be saved together, while cancel and dry-run remain read-only.
- Make coding-tool choice easier to scan by showing a short detected list
  first, exposing the full catalog on demand, and accepting a supported tool
  identifier directly even when it is not in the initial shortlist.

## 0.6.1 - 2026-08-04

- Make the global Dyro home, first-run setup, line creation, and Hotfix
  creation genuinely guided: show safe previews, offer meaningful defaults,
  support retry/back/cancel, and preflight every selected repository before
  any Git worktree mutation.
- Register setup Profiles with the global Console by default while preserving
  an existing default workspace, and make workspace, repository, Agent, and
  coding-tool management more readable and actionable.
- Expand the coding-tool catalog across CLI and desktop launchers, including
  Codex, Claude, Antigravity, ZCode, and Qoder-family tooling; unavailable
  tools remain informative rather than blocking a workspace launch.
- Refresh the read-only Console into a compact Signal Room command center and
  align terminal output with semantic colors, clear status grouping, and
  graceful interruption recovery.

## 0.6.0 - 2026-08-04

- Add the native, local-first Continuation engine: versioned Objectives have
  explicit ownership, deterministic planning, bounded scheduling waves,
  budgets, triggers, attention projection, action journals, and supervised
  execution. It remains opt-in and explicitly confirmed, uses the existing
  Task execution and review APIs, and never bypasses the established review,
  sign-off, merge, or push boundaries.
- Add `dyro console`, a read-only local Web Console for registered workspaces.
  It binds only to loopback, exchanges a one-time browser fragment secret for a
  tab-scoped session, and shows health, attention, Task status, active
  Objectives, and safe next CLI commands without browser-initiated Core or
  project mutations and without external service access.
- Package the Console's fixed static resources in both wheel and sdist,
  validate their digest manifest before listening, and verify those resources
  from clean installed artifacts in CI and the release workflow.
- Harden execution identity, terminology policy scanning, signed evidence, and
  control-state handling for the new supervised surfaces.

## 0.5.6 - 2026-08-03

- Check the official PyPI endpoint at most once per local day on interactive
  home launches, cache the result in user-level Dyro state, and never block
  workspace entry when the network or state directory is unavailable.
- Add `dyro update check|now|enable|disable` and opt-in patch-only automatic
  updates with installer-aware, shell-free commands and post-update version
  verification; minor and major updates still require confirmation.

## 0.5.5 - 2026-08-03

- Add an availability-first coding-tool catalog with per-workspace history,
  non-binding project recommendations, and local default/pinned preferences.
- Detect Cursor Desktop separately from Cursor CLI and support OpenClaw as a
  workspace-scoped external runtime without granting Dyro delivery authority.
- Guide confirmed installation of missing tools with built-in shell-free argv,
  official-page fallback for remote scripts, and post-install version checks.

## 0.5.4 - 2026-08-03

- Add a zero-friction global `dyro` home that registers workspaces and lets
  users resume a recent workspace, development line, or task from any
  directory.
- Keep explicit workspace and Agent commands available for scripts, and make
  stale or unhealthy entries actionable without blocking healthy workspaces.
- Add a generic, team-owned workspace-blueprint contract with
  `dyro blueprint validate` and preview-first `dyro join` onboarding.
- Pin every repository in a joined development line to an immutable full
  commit SHA, keep anchors detached, and create isolated linked worktrees.
- Make joins resumable without overwriting unrelated targets, reject embedded
  credentials and symbolic-link redirects, and keep organization-specific
  repository details outside Dyro Core.
- Always show the interactive coding-tool picker before opening a line or task,
  and allow supported locally detected tools to open the workspace without
  granting them Dyro execution, gate, review, merge, or push authority.

## 0.5.3 - 2026-08-01

- Add a preview-first interactive `dyro setup` path, a read-only `dyro next`
  guide, and an explicit non-interactive mode for scripts and CI.
- Keep control state out of a Git project root by proposing a sibling
  workspace, preserve the source branch as the suggested base, and never
  register a detected Provider without an audited Core adapter contract.
- Synchronize newcomer guidance across all README translations, make Dyro's
  own test command discoverable, and prevent released-version changelog drift.

## 0.5.2 - 2026-08-01

- Close dispatch secret boundaries for task text and Provider results; real
  Providers now require explicit acknowledgement and read-only runs use a
  guarded context projection.
- Make `echo` an explicit offline simulation, strengthen dry-run validation,
  and expose discovery-only local Provider commands without treating them as
  executable adapters.
- Prevent public task-status changes from bypassing review, revalidate review
  evidence at merge, recover failed attempts to retryable state, and keep
  external QUESTION continuations on a monotonic provenance lineage.
- Verify trusted release-tag ancestry, lock the release build environment, and
  document the incident/yank response path before the next publication.

## 0.5.1 - 2026-07-31 (superseded)

> The Git tag and GitHub Release remain the historical record. The 0.5.1
> distribution is no longer available from PyPI; install or upgrade to 0.5.2
> or later.

- Remove the Docker-backed external semantic runtime from the default package,
  CLI, release validation, and CI; preserve its source, tests, and design
  history in the separate semantic-runtime archive.
- Remove the dispatch `stage5-bridge` so local provider dispatch has no runtime
  dependency on the removed Docker experiment.
- Run local dispatch edits in detached Git worktrees with hash-bound patches; make default dispatch truly asynchronous.
- Add atomic run claims and owner-token leases, bounded process-tree execution, sealed context reads, strict JSON results, safe GC, authenticated backend routing, and real parallel panels.
- Reject real CLI adapters in `strict` mode unless they can prove OS-level isolation; Codex/Claude permission profiles are no longer described as physical isolation.
- Route top-level `--root` / `--dry-run` safely into the dispatch surface and
  align ADR/design documentation with shipped behavior.

## 0.5.0 - 2026-07-30

- Ship first-party `experiments.*` modules in the `dyro` wheel (local agent dispatch L0–L4, external workflow runner Stage0–5).
- Add `dyro dispatch …` for local multi-agent dispatch (advisory only; never merge/push/signoff).
- Add `dyro runtime status|production-gate` for external semantic runtime status; production remains **NOT_READY**.
- Align ADRs, architecture, and multi-language READMEs with the packaging decision; embed Mermaid diagrams in READMEs (no tracked PNGs).
- Add dispatch boundary tests and CI wheel-install smoke for `dispatch` / `runtime`.
- Close the 2026-07-30 adversarial review board with Conditional Go (Final Arbitration).

## 0.4.1 - 2026-07-24

- Roll back partially created development-line worktrees when a later repository fails during `line create` / `hotfix create`.
- Serialize task merges into the same delivery line with a per-line merge lock (covers manual and auto-merge).
- Align `task daemon` with `task loop`: dispatch `backlog` and `assigned` tasks, honor dependencies/conflict groups via `check_dispatchable`.
- Read the package version from installed distribution metadata so `pyproject.toml` is the single source of truth.

## 0.4.0 - 2026-07-23

- Add `dyro setup` for one-command Profile discovery, state-directory setup, and an explicitly confirmed first development line.
- Add safe `config get/set` and `agent add/test` commands so common Profile and adapter changes do not require hand-editing TOML.
- Add portable external execution evidence bundles that run declared gates, bind clean task HEADs, reject unsafe ZIPs, and import through the existing evidence contract.
- Make Profile, line, Change Set, task-state, evidence, sign-off, and ledger writes atomic or lock-protected; task claims and state transitions now serialize across Dyro processes.
- Use deterministic, path-safe gate-log filenames and add Ruff to pull-request CI.

## 0.3.0 - 2026-07-23

- Fail closed on invalid TOML booleans instead of treating non-empty strings as enabled policy.
- Bind reviews and external sign-off to both the execution receipt and an exact per-repository task HEAD snapshot.
- Reject dirty, drifted, stale, or foreign task worktrees and detect reviewer source mutations.
- Enforce clean delivery-line worktrees as a non-optional transactional merge invariant.
- Preflight every repository before merging, roll back staged local merges on failure, and defer push until all local merges succeed.
- Make Change Set verification reject dirty delivery-line worktrees.
- Add pull-request CI, pin release Actions to immutable commits, and reduce release-artifact retention.

## 0.2.1 - 2026-07-23

- Establish a clean public Git root for the current DyroEngineeringFlow source snapshot; no functional changes from 0.2.0.

## 0.2.0 - 2026-07-23

- Generalize the control plane: remove project-specific public migration material and document the reusable Core/Profile boundary.
- Add per-repository base refs and declared `linked-worktree` / `anchor-reference` storage modes, with topology and branch checks in `doctor`.
- Add external-runner mode with one-time task claims, receipt-bound gate logs, evidence import, receipt-bound reviews, and optional external sign-off.
- Add cross-repository Change Sets that pin and verify clean delivery-line Git heads.
- Prevent repository discovery from importing version, task, or hotfix worktrees as duplicate anchors.

## 0.1.1 - 2026-07-23

- Add `dyro init --discover` to generate a Profile by scanning local Git repositories and their `origin` remotes.
- Add `dyro repo add` and `dyro repo list` so repository anchors can be managed without manually editing `dyro.toml`.
- Reject unsafe repository mount paths before writing a Profile.

## 0.1.0 - 2026-07-23

- Initial standalone DyroEngineeringFlow product and `dyro` CLI.
- Dynamic multi-repository workspaces, functional release lines and explicit-base Hotfixes.
- Agent adapters, task worktrees, decision gates, independent review, guarded merge and append-only ledger.
- Add MIT licensing, PyPI metadata, and trusted GitHub Actions publishing preparation.
