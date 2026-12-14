"""全国城市数据服务

数据源：app.data.cities 内置清单（342 个地级市/直辖市）。
- list_cities：接口读取入口，Redis 命中直读（key: cities:cn，TTL 7 天），
  miss 时自动灌入再读；Redis 不可用回落内置清单，功能不中断。
- sync_cities_to_redis：幂等灌入脚本入口（python -m app.scripts.sync_cities），
  也供接口懒加载复用。
"""
import json  # json：城市清单存进 Redis 要转字符串

import redis as redis_lib  # 起个别名，防止和别的 redis 变量撞名

from app.config import settings  # Redis 地址从配置里拿
from app.utils.app_logger import app_logger  # 全项目共用的日志对象
from app.data.cities import CITY_PROVINCE  # 代码里的城市清单，这才是数据源

_CITY_KEY = "cities:cn"  # Redis 里的键名
_CITY_TTL = 7 * 24 * 3600  # 城市清单变化极低频，7 天足够


_CLIENT: redis_lib.Redis | None = None  # Redis 客户端，第一次用时才建


def _redis() -> redis_lib.Redis:  # 取 Redis 客户端，整个进程共用一个
    """同步 Redis 客户端，进程内复用一个（客户端自带连接池，线程安全）

    以前每次调用都 from_url 新建客户端，每个请求都要重新建连；也没设超时，Redis 一挂，
    读一次、回灌一次要各等一个系统级的连接超时。阻塞的代价不在数据量，在连不上的时候
    """
    global _CLIENT  # 要改模块级变量，声明一下
    if _CLIENT is None:  # 还没建过
        _CLIENT = redis_lib.Redis.from_url(  # 建客户端
            # 自动解码成字符串；连接和读写都只等 2 秒，防止卡住
            settings.redis_url, decode_responses=True, socket_connect_timeout=2, socket_timeout=2,
        )  # 客户端建好了
    return _CLIENT  # 交回客户端


def sync_cities_to_redis() -> bool:  # 把城市清单灌进 Redis，成功返回 True
    """把内置城市清单整表重写进 Redis（幂等，重复执行只覆盖）"""
    try:  # Redis 可能连不上
        payload = [{"name": n, "province": p} for n, p in CITY_PROVINCE.items()]  # 拼成列表，每项有城市名和省份
        _redis().set(_CITY_KEY, json.dumps(payload, ensure_ascii=False), ex=_CITY_TTL)  # 转成 JSON 存进去，带过期时间
        app_logger.info(f"[cities] 城市清单已灌入 Redis: {len(payload)} 个")  # 记一条
        return True  # 成功
    except Exception as e:  # 灌入失败
        app_logger.warning(f"[cities] Redis 灌入失败: {e}")  # 记一条
        return False  # 失败不抛异常，缓存不能拖垮接口


def list_cities(q: str = "") -> list[dict]:  # 查城市，q 是搜索词
    """读取城市列表（Redis 优先，miss 自动灌入）；q 非空时按城市名/省份模糊匹配"""
    cities: list[dict] | None = None  # 城市列表，默认还没有
    redis_ok = True  # Redis 通不通，默认通
    try:  # Redis 可能连不上
        raw = _redis().get(_CITY_KEY)  # 先查缓存
        if raw:  # 缓存里有
            cities = json.loads(raw)  # 解析成列表
    except Exception as e:  # Redis 出错了
        redis_ok = False  # 记下连不上
        app_logger.warning(f"[cities] Redis 读取失败，回落内置清单: {e}")  # 记一条，接着用内置清单
    if cities is None:  # 缓存里没拿到
        cities = [{"name": n, "province": p} for n, p in CITY_PROVINCE.items()]  # Redis 读不到：回落内置清单
        if redis_ok:      # 只是缓存没命中才回灌；Redis 本身连不上就别回灌了，回灌也连不上，只会再等一次超时
            sync_cities_to_redis()  # 把清单灌回缓存
    q = q.strip()  # 搜索词去掉首尾空白
    if not q:  # 没搜索词
        return cities  # 返回全部
    return [c for c in cities if q in c["name"] or q in c["province"]]  # 城市名或省份包含搜索词就留下