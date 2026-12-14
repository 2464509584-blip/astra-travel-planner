# 知行旅行助手网页版

## 本机预览

在项目根目录运行以下命令。

~~~powershell
python -m http.server 8765 --bind 127.0.0.1 --directory frontend/site
~~~

保持终端运行，打开 [http://127.0.0.1:8765/](http://127.0.0.1:8765/)，点击「体验样例行程」。样例提供交通选择、住宿确认和每日行程。用规划表单可以切换高铁、航班或自驾。样例中的班次和价格只用于展示。

网页通过 HTTP 或 HTTPS 托管时，默认从同一地址的 `/api/v1` 请求后端。若直接双击 HTML 文件，默认访问本机 Docker 后端的 `http://127.0.0.1:8000`。`site/config.js` 支持设置独立 API 地址。网页和 API 分域时需在后端允许网页来源，并在 HTTPS 页面使用 HTTPS API。

## 部署到当前 Ubuntu 服务器

1. 将本目录作为 `frontend/` 上传到服务器项目根目录。用新版 `app/api/v1/messages.py` 更新服务器上的同名文件。
2. 在服务器中执行以下命令。第一段先更新 API 镜像，第二段把静态文件复制到 Nginx 网站目录。

```bash
cd ~/knowgo_travel_backend
sudo docker compose --env-file .env.test up -d --build api

sudo apt update
sudo apt install -y nginx
sudo install -d /var/www/knowgo
sudo cp -r frontend/site/. /var/www/knowgo/
sudo install -m 0644 frontend/knowgo.nginx.conf /etc/nginx/sites-available/knowgo
sudo ln -sfn /etc/nginx/sites-available/knowgo /etc/nginx/sites-enabled/knowgo
sudo nginx -t && sudo systemctl reload nginx
```

3. 如果这台云服务器尚未初始化业务表，在项目根目录执行一次。随后通过 Nginx 验证服务。

```bash
sudo docker compose --env-file .env.test exec api uv run --no-sync python -c 'import asyncio; from app.models.base import init_db; asyncio.run(init_db())'
curl -f http://127.0.0.1:8080/
```

4. 测试配置只在服务器本机的 8080 端口监听。在你的 **Windows PowerShell** 中建立 SSH 转发，把 `服务器公网IP` 换成腾讯云控制台中的地址。

```powershell
ssh -N -L 8080:127.0.0.1:8080 ubuntu@服务器公网IP
```

保持 SSH 窗口打开，在本机浏览器访问 `http://127.0.0.1:8080/`。验证登录、创建对话、流式回复、交通和住宿卡片提交、行程清单及重新打开历史对话。测试模式下可以保留云防火墙的 SSH 访问，并关闭之前用于临时联调的公网 8000 入站规则。

公开展示时，按域名配置 HTTPS 的 Nginx 站点，并继续代理同域 `/api/v1/`。图片代理由后端提供。前后端同域时，后端配置 `PUBLIC_BASE_URL` 可留空，使新生成的代理图片地址使用相对路径。

