# Omni IM Readonly MCP（微信 + QQ + 飞书三合一严格只读个人版）

简体中文 | [English](./README.md)

![Omni IM Readonly MCP 封面](./docs/cover.jpg)

继 [`wechat-readonly-mcp`](https://github.com/Sereneoned/wechat-readonly-mcp) 之后全新升级的**三合一中文 IM & 云文档只读 MCP Server 与 Antigravity 插件**：将 **微信 4.x + QQ (NTQQ) + 飞书** 统一收口为 **14 个严格只读 MCP 工具**，**100% 面向个人账号、无需公司/学校 IT 管理员审批**，共享 **PDF / Word / Excel / PPT / ZIP / 代码全文解析**、**图片解析与微信 V2/WXGF 解密**、**离线 SenseVoiceSmall 语音转文字**以及 **飞书云文档 / Wiki 纯 Markdown 读取**。

![三合一架构图](./docs/architecture.jpg)

---

## 核心特性

1. **三端统一跨平台检索**：忘了那个需求文档、报错截图或群里结论发在微信、QQ 还是飞书？一条 `im_search_messages(keyword="...", platform="all")` 或 `im_list_files(platform="all")` 一次性跨三端全搜齐。
2. **三端共用多模态与离线语音引擎**：
   - 统一文档解析：PDF、DOCX、XLSX、PPTX、HTML、源码、ZIP（自动修复 Windows GBK 中文文件名乱码）。
   - 统一离线语音转文字：原生解码微信 `media_0.db` SILK v3、**QQ NT 本地 `nt_data/Ptt/*.amr`（实测均为 `\x02#!SILK_V3`）** 及飞书音频，全部离线运行 `SenseVoiceSmall`（自动复用已有 `~/.wechat-readonly-mcp/asr_models`，零重复下载）。
3. **飞书纯个人账号直通跨组织外部群 & 共享云文档**：基于官方 `@larksuite/cli` (`lark-cli v1.0.100+`) 个人 DPoP 授权，无需公司管理员审批，实测可直接读取个人单聊、**跨组织外部群**以及**共享云文档 / Wiki / 表格**，自动拆包输出干净 Markdown。
4. **架构级严格只读（防 Prompt Injection 误发消息）**：
   - 14 个工具全部 `readOnlyHint: true`，压根不注册任何发送/回复/删除/修改工具。
   - 底层硬编码只读白名单：QQ OneBot 11 仅放行 16 个 `get_*` 查询接口；飞书 `lark-cli` 拦截一切 `+messages-send`/`+create`/`api POST` 写操作；直连 OpenAPI 仅允许 HTTP `GET` 与 `:readonly` 权限；全部返回包裹 `UNTRUSTED_IM_DATA`。

---

## 三大平台个人版接入方案

| 平台 | 最稳在线通道（信息最全） | 零配置本地层（开箱即用） | 可读取内容 |
|---|---|---|---|
| **微信 4.x** | 内置本地只读 SQLCipher 4 + 媒体解密引擎 | 自动识别 `xwechat_files` | 全部私聊/群聊、全局搜索、上下文、群成员、接收文件、V2/WXGF 高清图片解密（自动优先 `_h.dat` 原图 > `.dat` 标准图 > `_t.dat` 缩略图，零降采样，需 `av`/`ffmpeg` 解 WXGF）、离线语音转文字、收藏、公众号、朋友圈 |
| **QQ (NTQQ)** | 本机 **NapCatQQ (OneBot 11 HTTP)** 16 接口只读白名单 + 离线 JSON 导出归档 | 自动扫描 `Tencent Files/<QQ号>/nt_qq/nt_data/{File,Pic,Ptt}` | 实时/归档聊天记录、好友/群列表、群成员、群文件、合并转发，以及**零配置直接读取本机接收文件、图片与离线转写 `Ptt/*.amr` 语音** |
| **飞书 (Feishu)** | 官方 **`lark-cli` (`@larksuite/cli`)** 只读白名单 或 **直连 OpenAPI 个人 OAuth**（纯个人可用，零组织管理员！） | 本地下载目录 / Markdown 导出目录 | 个人单聊与外部群列表、跨群消息搜索、群成员、**个人与跨组织共享云文档（纯 Markdown）/ Wiki / 云空间检索** |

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

### 3. 可选：开启 QQ 实时文字聊天（本地文件/图片/语音零配置已可用）

```bash
# 本机启动 NapCatQQ 并开启 OneBot 11 HTTP (http://127.0.0.1:3000) 后：
python scripts/auth_helper.py qq --onebot-url http://127.0.0.1:3000
```

### 4. 查看三端实时状态与运行测试

```bash
python scripts/auth_helper.py status
python -m unittest discover -s tests -v
```

## 开源协议

MIT — 详见 [LICENSE](./LICENSE) 与 [THIRD_PARTY_NOTICES.md](./THIRD_PARTY_NOTICES.md)。
