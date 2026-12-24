# RocoTactics

**简体中文** | [English](README_EN.md)

《洛克王国：世界》轻量级 **PvP** 透明悬浮窗助手（纯 Python + PyQt5，面向 6v6 玩家对战，支持一键同步本地游戏数据）。

## 核心功能

- **透明置顶 HUD**：支持拖拽移动、四边缩放、折叠/展开、透明度与字体大小调节，全局快捷键 `F8`（显隐）/ `F9`（点击穿透）。
- **PvP 实时对战同步**：被动只读解析本机游戏通信流量，自动同步双方 6v6 阵容、血量、能量（含动态能量上限）、天气、局内临时等级（含突破 60 级上限）、换宠/补宠/复活/局内进化，以及三类 Buff 生命周期（离场清除 / 仅阵亡清除的随宠持久状态 / 场地印记继承）。
- **伤害预估与性格/面板联合反推**：采用 float32 确定性伤害引擎与任意等级六维公式（局内临时等级变化时自动按新等级重算），实时给出我方 4 技能伤害区间、克制倍率与斩杀判定；基于 31 种性格 × 0–60 离散个体联合约束，随有效实测伤害（含 50%–90% 固定减伤类应对防御）与先后手自动收窄对手性格与六维区间（自动过滤 100% 免伤、锁 1 血截断、未命中、被动/反击及未建模特殊状态防误判）；对手技能槽仅展示本局已实际释放的主动技能，未知技能保持空白。
- **一键本地数据更新**：浮窗 `≡` →「更新数据…」填入本机 `Win64\NRC\Content\Paks` 目录（或游戏安装根目录 / `.apk`）即可秒级增量更新精灵、技能、Buff 与协议库，无需等待二次发版。

## 快速使用

### 方式一：直接下载发布版（推荐，绿色免安装）

1. 前往本仓库 **Releases** 页面下载最新的 `RocoTactics-win64-v*.zip` 并解压到任意目录（绿色便携，不写注册表，删除文件夹即可卸载）。
2. 常用入口：
   - `启动_管理员抓包.bat`：自动申请管理员权限启动实时抓包（需系统已安装 [Npcap](https://npcap.com/)，建议在打开游戏前启动）。
   - `启动_演示模式.bat`：离线体验 6v6 演示对局（无需打开游戏）。
   - `RocoTactics.exe`：直接打开浮窗（可离线手动算伤或在 `≡` 菜单执行一键更新）。
   - `一键更新数据.bat` / `RocoTacticsUpdater.exe`：一键更新本地游戏数据。

详细使用说明见 [操作指南.md](操作指南.md)。

### 方式二：从源码运行

- Python 3.12+，安装依赖：
  ```bash
  pip install -r requirements.txt
  ```
- 启动与测试：
  ```powershell
  run.bat --demo            # 6v6 演示模式
  run.bat --auto-capture    # 实时抓包（需管理员权限 + Npcap）
  update.bat --status       # 查看本地库与解包引擎状态
  pytest tests -v           # 运行单元测试（无头环境可设 QT_QPA_PLATFORM=offscreen）
  ```

### 构建便携发布包

```powershell
# 需先将 tools/nrc_unpack_src/ 发布为 tools/NrcUnpack.exe（依赖 .NET 10 SDK 与 CUE4Parse rocom 分支）
pip install pyinstaller
python scripts/build_release.py --version 1.1.1
```
产物将生成于 `release/RocoTactics/` 与 `release/RocoTactics-win64-v1.1.1.zip`。

## 致谢与参考

- 数据解包链路参考 [rocom-parse](https://github.com/whoisnian/rocom-parse) 与 [CUE4Parse](https://github.com/whoisnian/CUE4Parse)（`rocom` 分支）。
- 协议解析核心参考 [Roco-Kingdom-Protocol-Parser](https://github.com/yuzeis/Roco-Kingdom-Protocol-Parser)。

## 免责声明

1. **仅供学习与研究**：本项目为个人开源技术研究项目，仅用于网络协议分析、桌面 UI 开发与数值计算学习，**禁止用于任何商业用途或违反游戏服务条款的行为**。
2. **仅做本地被动只读分析**：本项目仅对本机网络流量进行被动监听与本地数值推算，**不注入游戏进程、不读写游戏内存、不修改客户端文件、不拦截或篡改任何网络数据包，也不包含任何自动操作/脚本挂机功能**。
3. **风险自担**：使用本项目（包括但不限于实时抓包、本地资源解包等）所产生的一切后果与风险（含账号风险）均由使用者自行承担，作者不对任何直接或间接损失负责。
4. **版权归属**：《洛克王国：世界》及其相关名称、数据与美术资源版权均归原著作权方（腾讯 / 魔方工作室群）所有；本项目不包含游戏客户端本体及受版权保护的美术/音频资源。如涉及侵权，请联系删除。
