# 模特换脸工作台

本地运行的模特身份替换与表情候选工作台，当前版本 **v0.2.0**。支持火山方舟 Seedream 自动生成，保留完整原图、独立人物层、可编辑蒙版和人工复核记录。

## 功能

- 场景与参考素材导入，按人物选择参考组、单张参考或保留原脸。
- 原图、A/B/C/D 四种效果与身份参考并排比较。
- 默认效果：原表情还原、轻微自然笑、自然露齿笑、活力笑。
- 按人物绘制编辑蒙版，记录原图姿态，保护商品、帽子、衣服及背景。
- 新人物先生成并复核 A 的身份、姿态和五官覆盖，再放行 B/C/D。
- SQLite 持久队列、串行生成、暂停、中断恢复和定向返修。
- Seedream JSON 图片接口自动提交、下载和回填；密钥按服务独立加密保存。
- 后台导出 PSD：完整原图底层、独立人物像素层和可编辑蒙版。
- 文件重读、合并预览与蒙版外像素检查；Photoshop 原生重开状态单独记录。

## 安装与启动

运行环境：Windows、Python 3.10+。

```powershell
python -m pip install -r requirements.txt
```

双击 `启动后台.vbs`，再手动打开 `打开工作台.url`，或访问 <http://127.0.0.1:8769/>。
启动脚本不会自动打开浏览器、控制台或 Photoshop；双击 `停止后台.vbs` 停止本目录的服务。

启动脚本会查找当前用户或 Program Files 下常见的 Python 安装路径。使用其他 Python 环境时，可设置 `FACE_WORKBENCH_PYTHONW` 为对应 `pythonw.exe` 的完整路径。依赖需要安装到同一个 Python 环境。

默认端口为 8769，同一端口只运行一份工作台。开发时也可指定独立数据目录和端口：

```powershell
python server.py --data ./data --port 8769
```

## 首次使用

仓库只提供源码，不包含原始人像、模特参考、历史生成结果、API 密钥或本地数据库。首次运行会自动创建本机 `data/`，在页面新建批次后导入你自己的素材。

1. 导入场景和模特参考，建立参考组与逐人对应，明确确认对应关系。
2. 检查人物工作区、可编辑蒙版、原图姿态和遮挡保护。
3. 在“服务与后台设置”选择“火山方舟 Seedream · 自动生成”。
4. 填写你自己的方舟 API Key 并保存，点击“开始生成本人物四效果”。
5. 完成逐项复核并选用候选，再导出带蒙版 PSD。

## Seedream 配置

| 设置 | 默认值 |
| --- | --- |
| 接口 | `https://ark.cn-beijing.volces.com/api/v3/images/generations` |
| 模型 ID | `doubao-seedream-5-5-261028` |
| 分辨率 | `2K` |

开通模型、创建密钥和常见错误的处理步骤见 [Seedream 开通与密钥说明](docs/Seedream开通与密钥说明.txt)。模型 ID 和可用性以你的方舟账号及官方文档为准。

Windows 密钥使用当前用户的 DPAPI 加密，保存到 `data/seedream-key.bin`。也可使用 `FACE_WORKBENCH_SEEDREAM_API_KEY` 或 `ARK_API_KEY` 环境变量。Seedream 不会复用 `OPENAI_API_KEY` 或其他服务的通用密钥文件。

每次输入最多 10 张图片，包含原图工作区、可选 A 身份基准和模特参考。请求使用 Base64 图片，无需把素材另行发布成公共链接。最终回贴使用本地确认过的蒙版，生成结果仍须人工复核。

## 其他生成接入

- **兼容图像编辑 API**：适用于支持 multipart `image[]`、`prompt`、`model`、`n` 及可选 `mask` 的服务，需要按实际提供商联调。
- **Codex 协作队列**：导出任务清单，由已授权图像工具生成后回填。当前没有实现工作台直接自动调用 Codex 内置 Image。

Codex 协作的命令行入口：

```powershell
python worker_cli.py list
python worker_cli.py claim --job JOB_ID
python worker_cli.py complete JOB_ID --path "C:\path\to\actual-result.png"
```

## 测试与验证范围

```powershell
python -m unittest discover -s tests -v
node --check static/app.js
```

v0.2.0 在 Windows/Python 3.12 下通过了 30 项本机测试，覆盖队列与身份基准、Seedream 协议、自动提交和回填、Base64/URL 取图、凭据隔离、失败状态及 PSD 图层和蒙版。

HTTP 测试使用本机隔离服务和合成夹具，不代表真实 Seedream 换脸效果测试。程序不附带模型服务账号；实际账号权限、余额与出图质量需在你配置 API Key 后验证。

## 数据与备份

`data/` 保存图片副本、数据库、队列、导出结果及本地凭据，已通过 `.gitignore` 排除。停止后台后备份整个 `data/`。导入过程不会覆盖素材来源目录。

服务只监听本机 `127.0.0.1`。界面操作不自动通过身份或视觉检查，也不把文件读取检查记为 Photoshop 原生打开通过。
