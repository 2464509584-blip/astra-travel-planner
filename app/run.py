"""
启动脚本 - Windows 兼容版本（强制 SelectorEventLoop）
"""
import sys  # sys：判断操作系统
import asyncio  # asyncio：手动建事件循环
import selectors  # selectors：Windows 下选 Select 模式
import os  # os：设置环境变量
# 限制OpenBLAS单线程运行，解决内存抢占问题

os.environ["OPENBLAS_NUM_THREADS"] = "1"
os.environ["MKL_NUM_THREADS"] = "1"

if sys.platform == "win32":
    selectors = selectors.SelectSelector()
    loop =asyncio.SelectorEventLoop(selectors)
    asyncio.set_event_loop(loop)
    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())

import uvicorn
if __name__ == "__main__":
    config  = uvicorn.Config(
        "app.main:app",
        host="0.0.0.0",
        port=8000,
        reload=False,
        loop = "none"
    )
    server = uvicorn.Server(config)

    loop = asyncio.get_event_loop()
    loop.run_until_complete(server.serve())