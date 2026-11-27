# Omni IM Readonly MCP（四合一全能只读个人版）

简体中文 | [English](./README.md)

一个**完全面向个人、不涉及公司组织管理员、架构级严格只读**的四合一中文 IM & 文档 MCP Server 与 Antigravity 插件：将 **微信 4.x + QQ (NTQQ) + 飞书 + 钉钉** 统一收口为 **14 个标准只读工具**，共享 **PDF / Word / Excel / PPT / ZIP / 代码全文解析**、**图片解析与微信 V2/WXGF 自动解密**，以及 **本地离线 SenseVoiceSmall 语音转文字**。

---

## 核心特性

1. **跨四端统一检索**：忘了消息、文档或截图发在微信、QQ、飞书还是钉钉？一条 `im_search_messages(keyword="...", platform="all")` 或 `im_list_files(platform="all")` 一次性全网搜齐。
2. **四端共用多模态与离线语音引擎**：
   - 统一文档提取：PDF、DOCX、XLSX、PPTX、HTML、ZIP（自动修复 Windows GBK 中文文件名乱码）、各类源码。
   - 统一离线语音转文字：原生支持微信 `media_0.db` SILK v3、**QQ NT 本地 `nt_data/Ptt/*.amr`（实测均为 `\x02#!SILK_V3`）**，以及飞书/钉钉的 OPUS/OGG/AMR/MP3/WAV 音频，全部本地离线运行 `SenseVoiceSmall`（自动复用已有 `~/.wechat-readonly-mcp/asr_models`，无需重复下载）。
3. **架构级严格只读（防 Prompt Injection 误发消息）**：
   - 14 个工具全部 `readOnlyHint: true`，压根不注册任何发送/删除/修改工具。
   - 底层强制硬编码只读白名单：QQ OneBot 11 仅放行 16 个 `get_*` 查询接口；飞书 `lark-cli` 与钉钉 `dws` 严格拦截一切 `send`/`create`/`delete`/`update` 子命令；直连 OpenAPI 仅用 `GET` 且仅申请 `:readonly` 个人权限。
4. **完全个人版、优雅降级**：每个平台均采用**个人视角最稳且信息最全的路线**；未配置在线桥接的平台不影响其他平台，且本地已下载的 QQ/钉钉/飞书接收文件、图片、语音**零配置即刻可读**。

---

## 四大平台个人版接入方案

| 平台 | 最稳在线通道（信息最全） | 零配置本地层（开箱即用） | 可读取内容 |
|---|---|---|---|
| **微信 4.x** | 内置本地只读 SQLCipher 4 + 媒体解密引擎 | 自动识别 `xwechat_files` | 全部私聊/群聊、全局搜索、上下文、群成员、接收文件、V2/WXGF 图片解密、离线语音转文字、收藏、公众号、朋友圈 |
| **QQ (NTQQ)** | 本机 **NapCatQQ (OneBot 11 HTTP)** 严格只读白名单 + 离线 JSON 导出归档 | 自动扫描 `Tencent Files/<QQ号>/nt_qq/nt_data/{File,Pic,Ptt}` | 实时/归档聊天记录、好友/群列表、群成员、群文件、合并转发，以及**零配置直接读取本机接收文件、图片与离线转写 `Ptt/*.amr` 语音** |
| **飞书 (Feishu)** | 官方 **`lark-cli` (`@larksuite/cli`)** 只读白名单 或 **直连 OpenAPI 个人 OAuth**（自己建免费个人团队即可，不依赖公司管理员） | 本地下载目录 / Markdown 导出目录 | 会话列表、聊天历史、消息搜索、群成员、**飞书云文档（转 Markdown）、云空间、知识库 Wiki**、附件图片语音 |
| **钉钉 (DingTalk)** | 官方 **`dws` CLI** 只读白名单 或 **直连 OpenAPI 只读**（个人免费团队） | 自动扫描 `AppData/Roaming/DingTalk/<hash>_v3/{AudioFiles,ImageFiles,DTIMChatImageFiles,DingpanSync}` | 会话列表、未读会话、消息历史与搜索、**钉钉文档、待办、日程**、本地缓存文件/图片/音频 |

---

## 快速上手

### 1. 一键安装为 Antigravity 插件

```bash
git clone https://github.com/Sereneoned/omni-im-readonly-mcp.git
cd omni-im-readonly-mcp
python scripts/install.py --with-deps --with-asr
```

### 2. 查看四个平台实时状态

```bash
python scripts/auth_helper.py status
```

### 3. 按需开启个人在线通道

- **微信 4.x**：保持桌面版微信登录即可，零额外配置。
- **QQ (NTQQ)**：本地接收文件、图片、`Ptt/*.amr` 语音已立即可读；如需实时聊天历史与群文件，本机启动 NapCatQQ（开启 OneBot 11 HTTP `http://127.0.0.1:3000`），运行：
  ```bash
  python scripts/auth_helper.py qq --onebot-url http://127.0.0.1:3000
  ```
- **飞书（个人免费团队即可）**：
  - 推荐直接安装飞书官方 CLI：
    ```bash
    npm install -g @larksuite/cli
    lark-cli config init --new
    lark-cli auth login --recommend
    ```
  - 或用内置浏览器 OAuth 向导（仅申请只读 Scope）：
    ```bash
    python scripts/auth_helper.py feishu --oauth --app-id cli_xxx --app-secret yyy
    ```
- **钉钉（个人免费团队）**：安装钉钉官方 `dws` CLI 并运行 `dws auth login --device`。

---

## 运行自动化测试

```bash
python -m unittest discover -s tests -v
```
