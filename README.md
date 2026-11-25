# 站大爷可用代理 IP 文本池

从 [站大爷免费代理页](https://www.zdaye.com/free/) 抓取代理候选，
逐个验证后把可用代理写入项目根目录的
`E:\Codex\IP爬\proxies.txt`。每行一个可以直接配置到
HTTP 客户端的 `IP:端口`：

```text
1.2.3.4:8080
5.6.7.8:3128
```

默认使用 HTTPS 验证目标。只有成功访问
`VALIDATION_TARGET_URL` 且响应内容非空的代理才会写入文件。

## 安装

要求 Python 3.11 或更高版本：

```powershell
cd E:\Codex\IP爬
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -e ".[dev]"
Copy-Item .env.example .env
```

当前工作区已经创建了 `.venv`，可以直接跳到“抓取 IP”。

## 抓取 IP

抓取、验证并写入 `proxies.txt`：

```powershell
.\run.ps1
```

等价命令：

```powershell
python -m proxy_pool crawl
```

默认会保留文件中已有的记录，并将新验证成功的代理合并去重。
如果文件里有旧代理需要重新检查，请执行后面的“删除无效 IP”。

使用本次抓取结果完全替换旧文件：

```powershell
.\run.ps1 crawl --replace
```

指定其他文本文件：

```powershell
.\run.ps1 crawl --file D:\data\usable-proxies.txt
```

成功后会输出：

```text
文件: proxies.txt
源站候选: 80
去重后待验证: 72
验证通过: 9
本次新增: 9
文件当前可用总数: 9
```

如果源站返回 WAF、没有候选，或没有任何代理通过验证，程序会报错并
保持原文本文件不变。

## 删除无效 IP

重新验证 `proxies.txt` 中的每一行，删除格式错误和已经不可用的代理：

```powershell
.\run.ps1 clean
```

或者：

```powershell
.\clean.ps1
```

清理前默认创建 `proxies.txt.bak` 备份。指定文件：

```powershell
.\run.ps1 clean --file D:\data\usable-proxies.txt
```

不创建备份：

```powershell
.\run.ps1 clean --no-backup
```

清理过程会先直接检查验证目标是否可访问。如果目标本身不可达，程序会
停止且不修改文件，避免因为验证服务故障误删全部代理。

## 在 Python 中使用

读取文本文件中的第一个代理并访问 HTTPS 页面：

```python
from pathlib import Path

import requests

lines = [
    line.strip()
    for line in Path("proxies.txt").read_text(encoding="utf-8").splitlines()
    if line.strip() and not line.lstrip().startswith("#")
]

if not lines:
    raise RuntimeError("proxies.txt 中没有可用代理")

proxy_url = f"http://{lines[0]}"
response = requests.get(
    "https://httpbin.org/ip",
    proxies={"http": proxy_url, "https": proxy_url},
    timeout=15,
)
print(response.text)
```

使用 `httpx`：

```python
import httpx

with httpx.Client(proxy=proxy_url, timeout=15) as client:
    print(client.get("https://httpbin.org/ip").text)
```

文本中的代理地址本身使用 `http://`，即使目标网站是 HTTPS。代理是否能
访问 HTTPS，由抓取阶段的 `CONNECT` 验证结果决定。

## 配置

配置可以写在项目根目录的 `.env` 中，完整示例见
[.env.example](.env.example)。

| 变量 | 默认值 | 说明 |
| --- | --- | --- |
| `PROXY_FILE` | `proxies.txt` | 项目根目录下的代理文本文件；相对路径也从项目根目录解析 |
| `SOURCE_URL` | `https://www.zdaye.com/free/` | 源页面 |
| `SOURCE_MAX_PAGES` | `3` | 每次最多抓取页数，范围 1–10 |
| `SOURCE_REQUEST_INTERVAL_SECONDS` | `2` | 源站请求间隔，不能小于 2 秒 |
| `SOURCE_TIMEOUT_SECONDS` | `15` | 源站请求超时 |
| `SOURCE_RETRIES` | `3` | 源站请求重试次数 |
| `VALIDATION_TARGET_URL` | `https://httpbin.org/ip` | 文本代理验证目标 |
| `VALIDATION_TIMEOUT_SECONDS` | `5` | 单个代理单次验证超时 |
| `VALIDATION_CONCURRENCY` | `20` | 并发验证数量，最大 50 |
| `VALIDATION_ATTEMPTS` | `2` | 单个代理验证次数 |

也可以把 `VALIDATION_TARGET_URL` 改成你实际需要访问的 HTTPS 页面。
只要代理能通过它并得到非空 `2xx` 响应，就会被写入文件。

## 保留的旧 API

原 SQLite/FastAPI 模式仍然保留，但不是当前默认工作流：

```powershell
.\serve.ps1
```

该模式仍监听 `http://127.0.0.1:8000`。文本文件模式不需要启动服务。

## 测试

```powershell
python -m pytest
ruff check proxy_pool tests
ruff format --check proxy_pool tests
```

免费代理可能记录、修改或劫持流量。不要通过它们提交账号密码、Cookie、
支付信息或其他敏感数据。目标站当前可能返回 WAF `405`；本项目不会绕过
验证码或 WAF，被拦截时会保留原文本文件。

