# Omni IM Readonly MCP（微信 + QQ + 飞书 + 企业微信四合一严格只读版）

简体中文 | [English](./README.md)

![Omni IM Readonly MCP 封面](./docs/cover.jpg)

继 [`wechat-readonly-mcp`](https://github.com/Sereneoned/wechat-readonly-mcp) 与 3 合 1 版本之后全新升级的**四合一中文 IM & 云文档严格只读 MCP Server 与 Antigravity 插件**：将 **微信 4.x + QQ (NTQQ) + 飞书 + 企业微信 (WeCom)** 统一收口为 **14 个严格只读 MCP 工具**，共享 **PDF / Word / Excel / PPT / ZIP / 代码全文解析**、**图片解析与微信 V2/WXGF 解密**、**离线 SenseVoiceSmall 语音转文字**、**飞书云文档 / Wiki 纯 Markdown 读取**以及 **企业微信文档 (WeDoc) / 微盘 (WeDrive) 读取**。

![四合一架构图](./docs/architecture.jpg)

---

## 核心特性

1. **四端统一跨平台检索**：忘了那个需求文档、报错截图、微盘文件或群里结论发在微信、QQ、飞书还是企业微信？一条 `im_search_messages(keyword="...", platform="all")` 或 `im_list_files(platform="all")` 一次性跨四端全搜齐。
2. **四端共用多模态与离线语音引擎**：
   - 统一文档解析：PDF、DOCX、XLSX、PPTX、HTML、源码、ZIP（自动修复 Windows GBK 中文文件名乱码），自动覆盖微信接收文件、QQ `nt_data/File`、飞书下载目录以及**企业微信本地接收文件 & 本地同步微盘 (`WXWork/WeDrive`)**。
   - 统一图片解析：微信 V2/WXGF 原图解码、QQ 本地 `Pic`、飞书图片，以及**企业微信 `WXWork/Cache/Image` 缓存图（含无后缀图片自动识别 PNG/JPG/WEBP 魔数）**。
   - 统一离线语音转文字：原生解码微信 `media_0.db` SILK v3、QQ NT `nt_data/Ptt/*.amr`、飞书音频及企业微信本地语音缓存，全部离线运行 `SenseVoiceSmall`（自动复用已有 `~/.wechat-readonly-mcp/asr_models`，零重复下载）。
3. **云文档双覆盖（飞书云文档/Wiki + 企业微信文档/微盘）**：
   - 飞书：基于官方 `@larksuite/cli` (`lark-cli v1.0.100+`) 个人 DPoP 授权，无需公司管理员审批，直通个人单聊、跨组织外部群和共享云文档 / Wiki。
   - 企业微信：支持零配置本地 `WXWork` & 微盘读取 + 官方 `@wecom/cli` 只读封装 + 直连企业微信 OpenAPI 只读白名单 + 会话存档 (MsgAudit) JSONL 离线归档。
4. **架构级严格只读（防 Prompt Injection 误发消息）**：
   - 14 个工具全部 `readOnlyHint: true`，压根不注册任何发送/回复/删除/修改工具。
   - 底层四端全部硬编码只读白名单：QQ OneBot 11 仅放行 16 个 `get_*` 接口；飞书 `lark-cli` 拦截一切写命令；**企业微信 `wecom-cli` 仅放行只读查询命令，直连 OpenAPI 仅放行 19 个只读接口，任何 `/cgi-bin/message/send`、`doc delete`、`disk upload`、`mail send` 均直接抛出 `ReadOnlyViolationError`**；全部返回包裹 `UNTRUSTED_IM_DATA`。

---

## 四大平台接入方案

| 平台 | 在线通道 | 零配置本地层（开箱即用） | 可读取内容 |
|---|---|---|---|
| **微信 4.x** | 内置本地只读 SQLCipher 4 + 媒体解密引擎 | 自动识别 `xwechat_files` | 全部私聊/群聊、全局搜索、上下文、群成员、接收文件、V2/WXGF 高清图片解密（自动优先 `_h.dat` 原图 > `.dat` 标准图 > `_t.dat` 缩略图，零降采样，需 `av`/`ffmpeg` 解 WXGF）、离线语音转文字、收藏、公众号、朋友圈 |
| **QQ (NTQQ)** | 本机 **NapCatQQ (OneBot 11 HTTP)** 16 接口只读白名单 + 离线 JSON 导出归档 | 自动扫描 `Tencent Files/<QQ号>/nt_qq/nt_data/{File,Pic,Ptt}` | 实时/归档聊天记录、好友/群列表、群成员、群文件、合并转发，以及**零配置直接读取本机接收文件、图片与离线转写 `Ptt/*.amr` 语音** |
| **飞书 (Feishu)** | 官方 **`lark-cli` (`@larksuite/cli`)** 只读白名单 或 **直连 OpenAPI 个人 OAuth**（纯个人可用，零组织管理员！） | 本地下载目录 / Markdown 导出目录 | 个人单聊与外部群列表、跨群消息搜索、群成员、**个人与跨组织共享云文档（纯 Markdown）/ Wiki / 云空间检索** |
| **企业微信 (WeCom)** | 官方 **`wecom-cli` (`@wecom/cli`)** 只读白名单 或 **直连 OpenAPI（19 个只读接口白名单）** + **会话存档 MsgAudit JSONL / JSON 归档** | 自动扫描 `Documents/WXWork/<账号>/{Cache/File,Cache/Image,Cache/Voice,WeDrive}`（Win）及 `WeWorkMac/.../Profiles/<账号>`（macOS） | **零配置开箱读取本机接收文件、本地同步微盘文档、缓存图片（含无后缀图魔数识别）与离线语音转写**；接入 `wecom-cli` / OpenAPI / 会话存档后可读取会话与消息历史/检索、客户群/应用群成员、**企业微信文档 (WeDoc) / 微盘 (WeDrive)**、通讯录、日程与邮件 |

> **企业微信能力边界透明说明**：与个人微信 4.x 不同，企业微信客户端本地数据库（`Data/*.db`）经过企业级加密，本项目**不做侵入式内存 Hook 或破解**。本地接收文件、本地同步微盘、缓存图片与语音零配置即可读取；在线消息、文档、微盘、通讯录、日程、邮件通过官方合规的 `@wecom/cli`、只读 OpenAPI 或会话存档 (MsgAudit) 导出文件接入。

---

## 快速上手

### 1. 一键安装依赖与 Antigravity 插件

```bash
git clone https://github.com/Sereneoned/omni-im-readonly-mcp.git
cd omni-im-readonly-mcp
python scripts/install.py --with-deps --with-asr
```

### 2. 开启个人飞书（2 分钟扫码，零公司管理员）

```bash
npm install -g @larksuite/cli@latest --allow-scripts=@larksuite/cli
lark-cli config init --new --lang zh_cn
lark-cli auth login --domain im,docs,drive,wiki
```

*(也可使用内置只读 OAuth 向导：`python scripts/auth_helper.py feishu --oauth --app-id cli_xxx --app-secret yyy`)*

### 3. 开启企业微信（本机 `WXWork` 文件/微盘/图片/语音零配置已可用）

- **方案 A（推荐 — 官方 `@wecom/cli`）**：
  ```bash
  npm install -g @wecom/cli
  wecom-cli auth init
  wecom-cli auth show --status
  ```
- **方案 B（直连只读 OpenAPI — 读取企业微信文档 / 微盘 / 客户群 / 通讯录）**：
  ```bash
  python scripts/auth_helper.py wecom --corpid ww_xxx --corpsecret yyy --wedrive-space-id s_xxx
  ```
- **方案 C（离线企业微信 / 会话存档 MsgAudit JSONL 归档）**：
  ```bash
  python scripts/auth_helper.py wecom --archive-dir "/path/to/wecom_msgaudit_jsonl"
  ```

### 4. 可选：开启 QQ 实时文字聊天（本地文件/图片/语音零配置已可用）

```bash
# 本机启动 NapCatQQ 并开启 OneBot 11 HTTP (http://127.0.0.1:3000) 后：
python scripts/auth_helper.py qq --onebot-url http://127.0.0.1:3000
```

### 5. 查看四端实时状态与运行测试

```bash
python scripts/auth_helper.py status
python -m unittest discover -s tests -v
```

## 开源协议

MIT — 详见 [LICENSE](./LICENSE) 与 [THIRD_PARTY_NOTICES.md](./THIRD_PARTY_NOTICES.md)。
