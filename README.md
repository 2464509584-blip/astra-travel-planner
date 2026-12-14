# Astra Travel Planner

一款对话式旅行规划助手。用户可以在对话里确定目的地，逐段选择交通和住宿，然后生成按天组织的行程和预算。后端使用 FastAPI、LangGraph、PostgreSQL、Redis 和 MCP，前端是静态网页。

## 体验前端

在浏览器打开 [frontend/site/index.html](frontend/site/index.html)，点击「体验样例行程」。样例模式使用内置数据，可直接查看交通卡片、住宿确认和行程清单。

## 启动后端

安装 Docker 和 Docker Compose。在 PowerShell 中复制配置模板，再填写 `DASHSCOPE_API_KEY`、`JWT_SECRET_KEY`、`POSTGRES_PASSWORD` 和 `REDIS_PASSWORD`。地图、航班等数据源按需填写各自的配置。

```powershell
Copy-Item .env.example .env.test
```

配置好后构建服务并初始化业务表。

```powershell
docker compose --env-file .env.test up -d --build
docker compose --env-file .env.test exec api uv run --no-sync python -c 'import asyncio; from app.models.base import init_db; asyncio.run(init_db())'
```

服务默认监听 `http://127.0.0.1:8000`，接口文档位于 `/docs`。本机直接打开的前端默认连接这个地址。网站部署和反向代理配置见 [前端说明](frontend/README.md)。

## 离线验证

安装 uv，用 Python 3.13 同步依赖后运行指定场景。离线脚本使用假模型、模拟 MCP 数据和内存状态。需要为配置校验提供占位值时，使用示例配置创建本地 `.env` 即可。

```powershell
uv sync --frozen
uv run --no-sync python tests/offline/run_offline.py registry train_manual submit_train hotel_manual hotel_auto
```
