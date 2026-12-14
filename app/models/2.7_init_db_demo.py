"""验证建表：init_db() 按模型建出四张业务表，重复跑也不报错（需数据库）"""
import sys  # sys：改 sys.path、拿 stdout 都靠它
from pathlib import Path  # Path 面向对象的路径操作
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))   # 往上跳两级到项目根，项目里的模块才 import 得到

import asyncio  # asyncio：Python 的异步框架，协程、锁、任务都在这
import os  # os：拼路径、读环境变量都靠它

os.environ["DEBUG"] = "false"  # 关掉 SQL 回显，输出才看得清；想看建表 SQL 就删掉这一行

from sqlalchemy import text  # text 写原生 SQL

from app.models.base import engine, init_db  # engine：创建异步引擎；init_db：初始化数据库表
from app.utils.app_logger   import app_logger  # 全项目共用的日志对象

TABLES = ("users", "conversation", "message", "itinerary_plans")  # TABLES 存


async def main() -> None:  # 定义异步函数 main：不用传参，不返回值
    """建两次表，再去 information_schema 里核对"""
    await init_db()  # 等 init_db（初始化数据库表） 跑完
    await init_db()  # 第二次什么都不做：create_all 只建还没有的表
    async with engine.connect() as conn:  # 进入 engine.connect（叫 conn），出了这块自动收尾
        rows = await conn.execute(text(  # 执行这条 SQL，存到 rows
            "SELECT table_name FROM information_schema.tables "  # 传 「SELECT table_n…」
            "WHERE table_schema = 'public' AND table_name = ANY(:names) ORDER BY table_name"  # 文字接上一行（相邻字符串 Python 会自动拼起来）
        ), {"names": list(TABLES)})  # 这一行放：空元组、一个字典
        found = [r[0] for r in rows]  # 遍历 rows，拼成列表，存到 found
    app_logger.info("四张业务表已就位：{}", found)  # 记一条日志：四张业务表已就位：…
    await engine.dispose()  # 释放 engine 的连接


if __name__ == "__main__":  # 直接运行这个文件才走这里，被 import 时不走
    # 脚本输出要每次一样：去掉时间戳和颜色，只留级别、模块名和消息
    app_logger.remove()
    app_logger.add(sys.stdout, format="{level} | {name} | {message}")  # 只留级别、模块名和消息，输出才对得上课件
    asyncio.run(main())  # 启动事件循环，把 main 跑起来