# GsMiaoSync

GsCore 与 Miao-Yunzai 的本地账号同步插件，用于互通 QQ 绑定、游戏 UID、米游社账号、SK 根凭据和派生 CK。

当前版本：`0.1.0` 测试版。

## 安装

同一个仓库分别放入两边插件目录：

```bash
git clone https://github.com/cj0928/GsMiaoSync.git /path/to/gsuid_core/gsuid_core/plugins/GsMiaoSync
git clone https://github.com/cj0928/GsMiaoSync.git /path/to/Miao-Yunzai/plugins/GsMiaoSync
```

Miao 侧需要已安装 `xiaoyao-cvs-plugin`。

GsCore 侧创建配置：

```bash
cd /path/to/gsuid_core/gsuid_core/plugins/GsMiaoSync
mkdir -p data
cp config.example.json data/config.json
```

编辑 `data/config.json`，只填写两个主目录：

```json
{
  "gsuid_core_dir": "/home/user/gsuid_core",
  "miao_yunzai_dir": "/home/user/Miao-Yunzai"
}
```

数据库与 xiaoyao 路径由主目录自动推导。缺少目录、数据库或 xiaoyao 时，同步功能保持关闭。

## 使用

主人命令：

- `互通路径`：查看推导出的文件和目录。
- `互通状态`：查看用户数、待同步数、冲突、跳过和上次结果。
- `互通预检`：只读分析，生成确认编号，不写数据库。
- `互通同步确认 <编号>`：备份后应用预检结果。

Miao 侧 `#gsmiao状态` 可查看伴随端是否加载。

正常使用流程：预检 → 查看结果 → 确认同步 → 重启两边 bot。手动应用前建议先停 Miao，避免进程缓存覆盖外部写入。

## 同步规则

- SK 是根凭据，CK 是派生的。同一米游社账号只保留一份有效 SK。
- 两边 SK 不同且都有效时不覆盖；只有确认一边有效、另一边失效时才替换。
- UID、主 UID、米游社账号冲突不会自动猜；缺完整 SK/CK 的 Miao 普通用户会列为“跳过”。
- Miao 登录或面板刷新事件由 GsCore 后台处理；需要修复 Miao 时通过本地 inbox 指令交给 Miao 原生接口。
- 不会把面板评分、伤害计算结果直接互拷。

## 同步范围

会同步：QQ 身份、游戏 UID 绑定、米游社账号、SK、派生 CK。

不同步：角色面板、武器、天赋、圣遗物、背包、材料、手动配装快照、签到推送和群排行。

## 注意

- `data/` 存运行配置、脱敏报告和数据库备份，已从 Git 忽略。
- 写入前会自动备份两边数据库和 xiaoyao SK 目录。
- 不要手工修改同步生成的备份文件；恢复前先停止两个 bot。
- 建议先在测试服或备份环境验证，再用于生产。
