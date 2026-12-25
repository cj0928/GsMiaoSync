# GsMiaoSync

GsCore 与 Miao-Yunzai 的本地账号桥：默认只做预检，写入必须由主人再次确认。

> **当前发布状态**：0.1.0 审查版。账号、绑定、SK、派生 CK 的离线同步核心可用。Miao 登录/面板刷新事件、GsCore 后台消费者、GsCore 自写以及 Miao inbox 原生适配器均已实现；Miao inbox 在线写入和长期后台轮询仍需其他维护者按 `AI_REVIEW_LOG.md` 复核后再用于生产。

## 安装

把本目录放到 `gsuid_core/gsuid_core/plugins/GsMiaoSync/`，复制配置并填写两个主目录：

```bash
mkdir -p gsuid_core/gsuid_core/plugins/GsMiaoSync/data
cp config.example.json gsuid_core/gsuid_core/plugins/GsMiaoSync/data/config.json
```

```json
{
  "gsuid_core_dir": "/home/user/gsuid_core",
  "miao_yunzai_dir": "/home/user/Miao-Yunzai"
}
```

插件只从这两个主目录按固定布局定位数据库和 xiaoyao YAML。`data/` 已被 git 忽略，包含运行配置、脱敏报告和数据库备份，禁止提交到仓库。

### Miao 伴随端

同一个仓库也可以直接克隆到 Miao 插件目录：

```bash
cd /path/to/Miao-Yunzai/plugins
git clone https://github.com/cj0928/GsMiaoSync.git
```

Miao 加载根目录 `index.js`。伴随端只负责发出 `mys_login_success`、`panel_refresh_success`、`panel_refresh_auth_failed` 事件，不直接改 CK/SK；事件写入 `<Miao主目录>/data/gsmiao-sync/events/`，不含令牌原文。GsCore 侧 `gscore_hooks.py` 也在原生凭据保存和原神角色数据刷新出口发同构事件。发送 `#gsmiao状态` 可以查看 Miao 伴随端是否已加载和待处理事件数。

## 边界

- 身份键：QQ（仅纯数字 QQ 用户，忽略群聊、缓存别名与平台账号）。
- 凭据键：`ltuid`（米游社账号），不是游戏 UID。同一账号的 Stoken 是账号级凭据。
- 绑定：按游戏合并 UID；两边主 UID 不同只报告冲突并保持原状，不自动选胜出方。
- 根凭据是 SK（Stoken），CK 是派生缓存。只在一侧存在 SK 时，自动把同一 SK 发布到另一侧；两边 CK 不同不算冲突，各自可用 SK 重新换取。
- 如果两边此前分别扫码产生了两份不同 SK，绝不拼接两场会话字段，也没有权威端。只有只读健康检查确认“一份有效、另一份失效”时，才把整份有效 SK 发布到失效端；两边都有效、都失效或网络无法确认时都保持原状等待下次检查。
- SK YAML：xiaoyao 的 `data/yaml/<QQ>.yaml` 可能只以一个游戏 UID 作 key；写入保留原 key 与 region，只更新账号级令牌。
- 当前范围仅含 QQ 身份、游戏 UID 绑定、米游社账号、SK 与派生 CK；角色面板、武器、天赋、圣遗物和其他游戏数据不进入同步计划。
- 对称发布：Miao-only 的账号可创建 GsCore 用户、绑定、SK 与由同场 SK 换得的 CK；Gscore-only 账号同样可创建 Miao 对应记录。
- 日志、计划、状态只含字段名、计数、截断 SHA-256 摘要，不含 CK/SK/URL。

## 启用

复制 `config.example.json` 为 `data/config.json`，只需要填写 `gsuid_core_dir` 和 `miao_yunzai_dir` 两个主目录。数据库固定为 `<gsuid_core_dir>/data/GsData.db`、`<miao_yunzai_dir>/data/db/data.db`；xiaoyao 固定为 `<miao_yunzai_dir>/plugins/xiaoyao-cvs-plugin`。

启动时检查两个主目录、两个数据库以及 xiaoyao 的 `index.js`、`apps/`。未安装或安装不完整时同步功能保持休眠，状态/路径命令报告原因，预检与应用都会拒绝。`互通路径` 可查看最终推导路径。

生产应用时先停 Miao（Sequelize 有进程内用户/CK缓存）。插件做：

1. 只读快照与差异计划；
2. 临时文件 + fsync + 原子替换 YAML，权限 600；
3. SQLite `BEGIN IMMEDIATE` 事务；
4. 应用前 SQLite backup API 备份两边 DB 与 YAML 目录；
5. 文件锁避免并发；计划编号防止预检后数据变化；
6. 应用后重启两边 bot，重新生成派生面板缓存。

命令（主人）：`互通状态`、`互通预检`、`互通同步确认 <12位预检编号>`（兼容 `gs` 前缀）。

## 已知限制

- 这是账号/绑定/SK/CK 桥。面板、武器、天赋和圣遗物不在当前范围。
- 只有同时满足“两边都有原生消费端、字段可无损映射、有往返/幂等测试”的数据才进入同步；支持矩阵见 `capabilities.py` 和 `互通状态`。
- 自动事件链路已包含 Miao inbox 原生模型适配；在隔离实机复核前，手动应用仍应停止 Miao，不能以自动链路替代人工备份。
- 写入失败会保留备份；恢复需停两边后替换 DB/YAML，再启动。
