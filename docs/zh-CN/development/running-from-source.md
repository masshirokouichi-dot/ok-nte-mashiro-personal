# 从源码运行

## 环境准备

- Python 3.12。
- 推荐安装 [uv](https://docs.astral.sh/uv/)。
- Windows 开发环境。

```bash
git clone https://github.com/BnanZ0/ok-nte.git
cd ok-nte
uv sync
```

## 启动

```bash
# 正式入口
python main.py

# 调试入口，输出更详细的日志
python main_debug.py
```

调试入口会直接加载项目 `plugins/` 下包含 `manifest.json` 的插件源码。同一
`file_name` 同时存在于源码目录和 `ok_import/` 时, 优先加载源码; 其他已安装
插件照常加载。修改插件后保存并重启 `main_debug.py` 即可, 不需要重新打包安装。
正常入口 `main.py` 仍只使用已安装插件。此功能不会自动热重载正在运行的任务。

## 测试与静态检查

仓库使用 `unittest`。有本地虚拟环境时，优先使用它的解释器：

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -p "*.py" --top-level-directory .
.\.venv\Scripts\python.exe -m py_compile src\flow.py
```

如已安装 Ruff，可运行：

```powershell
ruff check .
```

## 构建文档站点

文档依赖与应用依赖分离。安装后可生成可由任意静态网站服务器托管的 HTML：

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-docs.txt
.\.venv\Scripts\python.exe -m mkdocs build --strict
```

默认输出目录为 `site/`。本地预览可运行：

```powershell
.\.venv\Scripts\python.exe -m mkdocs serve
```
