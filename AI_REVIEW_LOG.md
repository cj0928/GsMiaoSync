# GsMiaoSync 自动事件链路审查日志

> 状态：待其他 AI / 维护者审查，确认前请保留本文件。
> 范围：QQ 身份、游戏 UID 绑定、米游社账号、SK 根凭据、派生 CK。面板/背包不在范围内。

## 设计目标与不变量

1. SK 是账号级根凭据，CK 是派生缓存；不能把两次扫码的字段拼成一份。
2. 两边 SK 相同即可用；不同非空 SK 只有“明确一个有效、另一个明确失效”时才替换。两边都有效、任一未知、网络/限流/验证码异常都不写。
3. 每个进程只写自己的原生数据库。GsCore 不直接写运行中的 Miao SQLite，Miao 也不直接写 GsCore SQLite。
4. Miao 登录/刷新事件只含 QQ、ltuid、UID、结果和摘要，不含 CK/SK。
5. GsCore→Miao 的修复需要把整份凭据交给 Miao 原生适配器，因此本地 inbox 指令文件暂时含原始凭据，必须 0600、原子创建、成功后立刻删除。
6. 没有权威端配置；不因“刚登录”覆盖另一边仍确认有效的不同会话。
7. 写入前备份；SQLite 单事务；YAML 保留其他 ltuid 条目并原子替换。

## 自动链路

```text
Miao 原生登录/面板刷新结束
  -> Miao 伴随 hook 仅发脱敏事件到 <Miao>/data/gsmiao-sync/events
  -> GsCore 后台 consumer 原子 rename 领取 *.json
  -> 读取两边只读快照，event plan（必要时验证冲突 SK）
  -> 目标是 GsCore：本轮进程内按事务更新 GsCore DB
  -> 目标是 Miao：写 0600 inbox 指令到 <Miao>/data/gsmiao-sync/inbox
  -> Miao 伴随端每 3 秒扫描 inbox，经 MysUser/NoteUser 原生模型更新 CK/账号
  -> 成功后删除 inbox 指令；事件原文进 processed/，失败重试后进 failed/
```

### 事件类型

- `mys_login_success`：Miao `User.bing` 返回后，核对本地 MysUsers 确实保存了本次 cookie_token，且 xiaoyao YAML 存在，才发事件。
- `panel_refresh_success`：Miao `Player.refreshProfile` 成功返回后发事件；同一分钟同凭据去重。
- `panel_refresh_auth_failed`：只匹配 -100/登录失效/Cookie 失效等明确错误；超时、429、维护不发修复事件。

### GsCore consumer

- 在 GsCore 插件加载时若已有事件循环，启动后台 task；循环间隔 `event_poll_sec` 默认 3 秒。
- `process_once` 是核心可测入口：先 `os.replace(original, name.processing.pid)` 原子领取，避免多实例重复。
- GsCore 目标动作调用 `apply_miao_to_gscore`；如果计划动作没有产生任何写入，视为异常而不是静默归档。
- Miao 目标动作生成指令；指令文件写完 fsync 后才归档原事件。
- 解析/应用异常最多重试 `event_max_attempts` 默认 3 次；记录错误类型，不记录凭据。
- processed 文件保留 7 天，failed 保留 30 天；`results.jsonl` 摘要保留作审计。

### Miao inbox

- `miao-inbox.js` 校验指令身份/完整性；原子领取并调用 `applyNativeDirective`。
- native adapter 使用 `MysUser.create -> setCkData -> addUid -> save -> NoteUser.addMysUser/save`。
- YAML 只更新 stuid 与指令一致的 entry；若需新增但 UID 归属不唯一则拒绝，不猜测。
- 失败文件保留 `.failed` 诊断（可能含凭据，权限 600），成功立即删除。

## 已修复的审查项

- plan_id 只哈希 actions，忽略 generated_at/warnings。
- 确认命令接受有无 `gs` 前缀。
- GsCore 原神读取列 `uid`。
- SK 验证仅明确认证错误返回 False；其他错误 None。
- Miao SK YAML 按 stuid 分账号解析/更新，不把第一条复制给所有条目。
- Cookie v1/v2 分别序列化。
- GsBind-only 用户参与计划；缺 SK/CK 的不完整凭据显式冲突，禁止幽灵计划。
- 损坏 JSON 只解析一次；文件锁移到线程并加陈旧清理；主人路径来自 config；多行 gsuser 不在歧义时猜测。
- Miao refresh 按玩家游戏解析 ltuid；状态命令限主人；路径基于插件位置；登录事件核对本次 CK 真正保存。

## 测试

- Python：15 项。包含 SQLite 真库往返幂等、gs_uid 读取、多 ltuid YAML 隔离、事件创建 GsCore、坏事件重试不应用。
- Node：4 项纯函数测试（错误分类、身份校验、无凭据事件、spool 原子幂等）。
- Miao 真实加载器：插件数由 43→44；普通测试用户执行状态命令被主人权限拒绝。

## 仍请重点审查 / 尚未实测

1. `applyNativeDirective`（Miao 在线应用 inbox）只做了加载/语法和纯函数验证，尚未用隔离 Miao DB 做端到端真实写入；尤其确认 `MysUser.setCkData`、`addMysUser` 在当前 Miao 版本缓存语义。
2. GsCore 后台 task 由导入时 running loop 启动；尚未在实际长期运行 GsCore 进程中观察多轮轮询。`process_once` 集成测试已通过。
3. 目前只有 Miao 端原生 hook。GsCore 自己扫码登录/刷新面板尚未发事件；因此自动修复方向当前是 Miao 事件 → GsCore 自己写，以及 Miao 认证失效 → GsCore 下发 Miao inbox。GsCore 登录后自动推 Miao 仍需 GsCore 原生 hook。
4. 事件重试编号会形成 `id.retry1.retry2.json` 这类文件名；幂等/归档已测试基础路径，建议审查重复投递与极端崩溃窗口。
5. inbox 失败文件含原始凭据且当前不自动清理，需评估加密/保留周期；成功的正文会立即删除。
6. `apply_miao_to_gscore` 对同一 bot+QQ 的多条 `mys_id IS NULL` 记录拒绝猜测；此时会报错/重试，需要人工整理旧记录。

## 第二轮审查修复（本地，尚未上传）

- `plan_for_event` 只截取事件 QQ，并进一步只保留事件 ltuid 的凭据动作；新增跨 QQ、同 QQ 多 ltuid 隔离测试。
- inbox 指令文件名包含 event_id/qq/ltuid/动作类型，不再互相覆盖；v2 别名 SK 先标准化为 stuid/stoken/ltoken/mid。
- YAML 仅更新本次 plan 明确批准的 ltuid；新增“42 获准更新、99 有效冲突保持不动”测试。
- owned UID 增加 per-credential 维度；Miao 写入和 inbox 指令使用该凭据自己的 UID。
- 消费者使用 sync_lock、写入前 SQLite Backup API 备份、DB 操作移入线程；无 pending event 时不拿锁不备份。
- processing 超时恢复；inbox 防重入；临时指令文件 finally 清理；失败收件箱立即删除明文，只留脱敏错误摘要。
- 坏事件重试保留原始字节/JSON；EventLedger 正式接入，已成功 event_id 重复投递只归档为 duplicate。
- Miao-only CK 没有 SK 时先生成 conflict，不再提前产生创建用户/绑定/主 UID 的幽灵计划。
- Miao 面板 ltuid 改为按具体游戏归属反查；bing 钩子路径改用 ROOT；health 仅 -100 判失效；主人优先使用原生 user_pm；状态汇总纳入 SK 发布动作；README 冲突/命令说明同步。

本轮验证：Python 18 项通过；Node 纯函数 4 项通过；Miao inbox 的 YAML 多账号保护与失败脱敏一次性 Node 验证通过。

## GsCore 原生 hook（本地新增，尚未上传）

- `gscore_hooks.py` 包装 GsUser 的 `update_data_by_xx/insert_data`：只有本次写入 cookie/stoken 且返回成功，才从 GsCore 只读快照核对真实凭据并写 `source=gscore` 的 `mys_login_success`。
- 包装 GenshinUID `to_data_by_mys.mys_to_data`：列表结果发 `panel_refresh_success`；字符串/异常仅在明确认证失效时发 `panel_refresh_auth_failed`。
- GsCore 事件同样写共享 events 目录，内容只有 QQ/ltuid/UID/哈希；consumer 已允许 `source=gscore`，登录后向 Miao 生成 inbox 指令时走 Miao 原生适配器。
- 本地 GsCore 环境已实际调用安装函数，GsUser hook 标记为 True；未触发真实扫码写库，也未发测试垃圾事件。

仍未解决/未端到端实测：`applyNativeDirective` 的真实隔离 DB 原生写入仍待实测；GsCore hook 需要在下一次真实原生登录/刷新时观察事件；消费者可在实际长期运行 GsCore 进程中继续观察。

## 第三轮审查修复（本地，尚未上传）

- Miao inbox 失败摘要移到 `inbox/failed/`，扫描排除 `.failed.json`；正式 `miao-inbox.test.mjs` 连跑两轮断言不递归。
- 面板事件改为遍历该 QQ 的 `mysUsers`，用 `hasUid(uid, game)` 找唯一匹配；多个匹配不猜。
- GsCore 登录 hook：兼容 insert_data 位置参数、按 ltuid/凭据私有 UID 精确匹配、仅单一凭据时允许 user_id-only；要求 CookieToken 与 Stoken 均存在，事件编号包含两者摘要，避免分步写库被去重。
- GsCore 面板 hook：只对 `owned_by_credential` 证明拥有该 UID 的凭据发事件，不再按 gsbind 中所有绑定者广播。
- 后台消费者运行循环和主人命令入口会幂等懒安装 GsCore hooks；每次触发重新调用 load_config，消除陈旧配置。
- 空队列短路改为同时检查 `.processing.*`，允许崩溃残留在重启后恢复。
- Miao inbox 先 prepare YAML（归属歧义直接拒绝），通过后才写原生 DB，最后提交 YAML；新增正式 Node 测试 3 项。
- 新 GsCore 行只使用该 ltuid 的私有 owned UID；缺完整凭据时不生成 gscore set_primary；备份名加入随机后缀。

本轮验证：Python 18 项通过；Miao 端正式 Node 测试共 7 项（miao-core 4 + miao-inbox 3）通过。

仍需实机复核：`applyNativeDirective` 对隔离真实 Miao DB 的 `MysUser` 原生写入；GsCore hook 真实登录/刷新出口；长期运行消费者日志。

## 第四轮审查修复

- 面板 hook 保留原异常对象并原样 `raise`，事件 detail 携带原错误摘要，不再改成泛化 RuntimeError。
- 登录 hook 同时合并 uid/sr_uid/zzz_uid，按凭据私有 owned 集合匹配；兼容位置 dict、insert_data 位置参数和关键字 `by=`。
- 登录事件要求 CookieToken+Stoken 都存在，nonce 包含两者摘要。
- Miao 登录 hook 解析纯 v2 的 ltuid_v2/account_id_v2。
- set_primary 写入仅更新归属 ltuid 明确且匹配的 gsuser 行，归属不明确跳过。
- GsCore hooks 安装改为同步直接执行；后台循环仍幂等重试面板模块加载。
- 备份源 SQLite 以 mode=ro URI 打开；EventLedger 增加 contains() 先清理过期项。
- 消费者集成测试把 DATA_DIR patch 到临时目录，不污染运行数据。
- 新增 test_gscore_hooks.py 三项 mock 测试：位置/关键字 by、sr_uid 精确归属、原异常不被篡改。

第四轮验证：Python 21 项通过；Miao 正式 Node 7 项通过。`applyNativeDirective` 隔离真库实测仍是上线前唯一主要验证项。
