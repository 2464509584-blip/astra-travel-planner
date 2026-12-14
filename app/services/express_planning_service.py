"""快速通道：表单勾了"全程交给 AI 自动确认"时，不走多轮状态机，一口气做完

流程：同时查好交通、酒店、天气 → 用规则挑出交通和酒店 → 让模型交一份结构化行程 → 代码算预算 → 存起来。

为什么要单独做一条路：状态机是为一问一答设计的，每轮模型都要想 8~17 秒，用户什么都不用选的时候这些等待全是浪费。
自动确认走状态机要两分半左右，快速通道大约一分钟。手动确认模式不受影响，还是走状态机。

第一步先把表单读成结构化的需求：表单是前端拼好的一段文字，后端没有现成的字段，
所以用 with_structured_output 调一次模型（3 秒左右）提取；提取出来不是自动确认，就交回状态机
"""
from datetime import datetime, timedelta  # 算日期
import asyncio  # asyncio：并发查数据
import json  # json：解析天气、数参数字数
import time  # time：记模型调用耗时

from pydantic import BaseModel, Field  # BaseModel 定模型要返回的结构
from langchain_community.chat_models import ChatTongyi  # 千问客户端，结构化提取用它

from app.core.events import ROLE_ASSISTANT, make_event  # 造事件帧
from app.core.intent import detect_intent  # 词表意图：判断勾没勾自动确认
from app.config import settings  # 模型名和 key 从配置里拿
from app.utils.llm_factory import get_qwen_llm  # 写行程和状态机用同一个模型客户端
from app.utils.app_logger import app_logger  # 全项目共用的日志对象
from app.core.trip_schedule import ordered_play_cities

def _to_float(value, default: float = 0.0) -> float:  # 安全地转小数，转不了用默认值
    """安全转 float，转不了给默认值"""
    try:  # 可能转不了
        return float(value)  # 转小数
    except (TypeError, ValueError):  # 转不了
        return default  # 用默认值

def _hit_auto_confirm(content: str) -> bool:  # 判断这句话有没有勾"全程交给 AI"
    """表单里有没有出现"自动确认"那句话（不管中间有没有空格）"""
    # 判断用的词表在 app/core/intent.py，这里只是调一下
    return detect_intent(content).auto_confirm


class ExpressRequirement(BaseModel):  # 快速通道的需求结构，模型按它提取
    """快速通道要用的需求（从表单文字里一次提取出来）"""
    departure_city: str = Field(description="出发城市，未提及则为空字符串")  # 出发城市
    destination: str = Field(description="目的地城市，未提及则为空字符串")  # 目的地
    departure_date: str = Field(description="出发日期 YYYY-MM-DD，相对日期须换算为具体日期")  # 出发日期，相对日期要换算
    travel_days: int = Field(default=3, description="出行天数，未提及默认 3")  # 天数，默认 3 天
    adult_count: int = Field(default=2, description="成人数，未提及默认 2")  # 成人数，默认 2 位
    children_count: int = Field(default=0, description="儿童数（<12 岁），未提及默认 0")  # 儿童数
    budget_min: float = Field(default=0, description="人均预算下限（元），未提及为 0")  # 预算下限
    budget_max: float = Field(default=0, description="人均预算上限（元），未提及为 0")  # 预算上限
    auto_confirm: bool = Field(description="是否含『全程交给 AI 自动确认』")  # 有没有勾全程交给 AI
    transport_types: list[str] = Field(  # 交通方式
        default_factory=list,  # 默认空列表
        description="交通方式列表，取值 flight/train/driving，多选")  # 字段说明，模型看它取值
    food_preferences: list[str] = Field(  # 餐饮偏好
        default_factory=list,  # 默认空列表
        # 字段说明，模型看它取值
        description="餐饮偏好列表，取值 specialty(特色美食)/chain(连锁快餐)/local(本地小吃)")
    accommodation_types: list[str] = Field(  # 住宿偏好
        default_factory=list,  # 默认空列表
        # 字段说明，模型看它取值
        description="酒店偏好列表，取值 star_hotel(舒适/高端)/economy_hotel(经济型)/hostel(民宿特色)/youth_hostel(青年旅社)")
    travel_styles: list[str] = Field(  # 旅行风格
        default_factory=list,  # 默认空列表
        description="旅行风格列表，取值 relaxation/culture/adventure/food")  # 字段说明，模型看它取值


_EXTRACT_PROMPT = (  # 提取需求的提示词
    "从用户的旅行需求清单中提取结构化字段。今天的日期是 {today}。要求：\n"  # 告诉模型今天几号，相对日期才算得出
    "1. 日期必须是具体 YYYY-MM-DD（相对表述如今天/下周按今天日期换算）\n"  # 日期必须是具体日期
    "2. 枚举值严格按说明取值，清单未提及的列表字段给空列表\n"  # 枚举值不能乱写
    "2.5 destination：用户提到的**所有**想去城市都保留，多城用顿号连接（如'上海、北京'）；"  # 多个目的地都要保留
    "若其中某城与出发地相同也必须保留（出发地由 departure_city 字段单独承担，"  # 提示词接上一行
    "**严禁**因某城是出发地就从 destination 里剔除）\n"  # 提示词接上一行
    "3. auto_confirm 仅当出现『全程交给 AI 自动确认/无需逐步询问』类表述时为 true\n\n"  # 只有明确写了才算自动确认
    "需求清单：\n{content}"  # 用户的需求清单
)  # 提示词写完了


async def extract_requirement(content: str) -> ExpressRequirement:  # 把一段需求文字提取成结构化字段
    """调一次模型，把表单文字提取成结构化的需求（3 秒左右，用它来判断走不走快速通道）"""
    llm = ChatTongyi(  # 建千问客户端
        model=settings.qwen_model_name,  # 用配置里的模型
        api_key=settings.dashscope_api_key,  # 用配置里的 key
        temperature=0,  # 温度 0，提取要稳
    )  # 客户端参数配完了
    structured = llm.with_structured_output(ExpressRequirement)  # 让模型按固定结构返回
    result: ExpressRequirement = await structured.ainvoke(  # 调模型
        _EXTRACT_PROMPT.format(  # 把内容和今天的日期填进提示词
            content=content,  # 用户的话
            today=datetime.now().strftime("%Y-%m-%d"),  # 今天的日期
        )  # 填完了
    )  # 调用写完了
    _normalize_choices(result)  # 模型写的说法统一成固定取值
    app_logger.info(  # 记一条
        f"[express] 需求提取: dest={result.destination} date={result.departure_date} "  # 目的地和日期
        f"days={result.travel_days} auto={result.auto_confirm} "  # 天数和是否自动确认
        f"transport={result.transport_types} food={result.food_preferences}"  # 交通和餐饮
    )  # 日志写完了
    return result  # 交回需求


# 餐饮偏好：英文枚举和表单上的中文选项都认
_FOOD_WORDS = {"specialty": {"specialty", "特色美食"}, "chain": {"chain", "连锁快餐"}, "local": {"local", "本地小吃"}}


def _normalize_choices(req: ExpressRequirement) -> None:  # 把模型写的交通、餐饮说法统一成固定取值
    """提取出来的交通方式、餐饮偏好换成代码认的英文枚举（就地改），认不出的丢掉

    提取靠模型，字段说明里写了取值范围，但没有代码保证，模型偶尔会填中文（"高铁""特色美食"）。以前：
    - 交通只认英文：填了"高铁"就一段都不查，行程按"实时班次未查到"写，预算按每段 500 元估；
    - 餐饮拼提示词时直接按英文键取中文名，填了中文就 KeyError，这一轮报错。
    交通一个都认不出（或者没勾）按高铁，和状态机一样（train_flow.train_mode_requested：没勾航班、自驾就走高铁）
    """
    from app.capabilities.train_multi_segment.train_flow import _TRAIN_WORDS  # 高铁的说法表，和状态机共用
    from app.capabilities.flight_multi_segment.flight_flow import _FLIGHT_WORDS  # 航班的说法表
    from app.capabilities.driving_multi_segment.driving_flow import _DRIVING_WORDS  # 自驾的说法表

    def _pick(values: list, table: dict) -> list[str]:  # 小函数：按说法表换成固定取值
        """values 里每个值去 table 里认，认得的换成英文键（去重），认不出的丢掉"""
        out: list[str] = []  # 结果放这
        for v in values or []:  # 每个值
            key = next((k for k, words in table.items() if str(v).strip() in words), None)  # 找到它属于哪一类
            if key and key not in out:  # 认识，也没加过
                out.append(key)  # 加进结果
        return out  # 交回结果

    req.transport_types = _pick(req.transport_types,  # 统一交通方式
                                # 三种交通的说法表
                                {"train": _TRAIN_WORDS, "flight": _FLIGHT_WORDS, "driving": _DRIVING_WORDS}) or ["train"]
    req.food_preferences = _pick(req.food_preferences, _FOOD_WORDS)  # 统一餐饮偏好


# 能不能走快速通道：能就返回需求，不能返回 None
async def try_express_planning(user_id: str, content: str, stream, form: dict | None = None) -> ExpressRequirement | None:
    """看这条消息能不能走快速通道：能就返回提取好的需求，不能就返回 None，交回状态机

    只有勾了"全程交给 AI 自动确认"才走快速通道（用户明确这么要求的）。
    没勾的话，多目的地也和单目的地一样走状态机，一步步让用户确认：目的地 → 交通 → 酒店 → 餐饮 → 行程
    """
    if form:  # 有规划表单
        # 前端带了结构化表单：直接用表单上的值，不查词表、不调模型提取（省 3 秒左右，也不会读错）
        if not form.get("auto_confirm"):
            return None  # 没勾全程交给 AI，走状态机
        # 表单已经是结构化的，不用问模型
        req = ExpressRequirement(**{k: v for k, v in form.items() if k in ExpressRequirement.model_fields})
        _normalize_choices(req)  # 统一说法
    else:  # 没有表单
        # 第一关：查词表。普通消息在这里就挡掉了，一次模型都不用调
        if not _hit_auto_confirm(content):
            return None  # 这句话没勾，走状态机
        # 第二关：词表命中了，再花 3 秒左右让模型提取一遍复核，防止用户只是聊天时顺嘴提到"自动确认"
        # 目的地可以是空的：快速通道会自己选（见 run_express_planning）
        req = await extract_requirement(content)
    if not req.departure_city or not req.auto_confirm:  # 提取结果不合格
        app_logger.info("[express] 提取复核未通过，回落状态机")  # 记一条
        return None  # 走状态机
    # 日期和天数是后面所有查询的基础，先在代码里把好关：格式不对、日期过了、天数不是正数，都不走快速通道。
    # 提取的模型偶尔会把日期算错。高铁那边有日期检查，航班和酒店没有，
    # 错的日期会原样拿去查，查回来的结果还会被当成实时数据给用户看
    try:
        # 日期已过，或者天数不合法
        _bad = (datetime.fromisoformat(req.departure_date[:10]).date() < datetime.now().date()
                or req.travel_days < 1)  # 判断接上一行
    except (TypeError, ValueError):  # 日期写错了
        _bad = True  # 也算不合法
    if _bad:  # 不合法
        # 记一条
        app_logger.info(f"[express] 出发日期/天数不合法（{req.departure_date!r}，{req.travel_days} 天），回落状态机")
        return None  # 走状态机

    app_logger.info(  # 记一条
        f"[express] 命中快速通道: {req.destination or '(无目的地，AI 自动选定)'} "  # 目的地
        f"{req.departure_date} {req.travel_days}天"  # 日期和天数
    )  # 日志写完了
    return req  # 交回需求


class DestinationPick(BaseModel):  # 模型选目的地时返回的结构
    """自动选目的地时模型返回的结构

    以前是让模型"只输出一行：城市名|推荐理由"，代码再按竖线切开。
    可模型多说一句开场白、把竖线写成全角、或者换了行，代码就只拿到半截，而且不报错，
    直接交回状态机，用户只看到"没给我选目的地"。改成 schema 以后，字段和类型由 Pydantic 管
    """

    city: str = Field(description='目的地城市名，如"杭州"；只写城市，不带省份、不带"市"字')  # 城市名，只写城市
    reason: str = Field(description="推荐理由，40 字以内，说明为什么匹配这次出行")  # 推荐理由

_PICK_DEST_PROMPT = (  # 选目的地的提示词
    "你是目的地推荐专家。用户信息：从 {departure_city} 出发，{departure_date} 出行 "  # 用户信息
    "{travel_days} 天，{people} 人，人均预算≤{budget}元，交通方式：{transport}，"  # 人数、预算、交通
    "旅行风格：{styles}。\n"  # 旅行风格
    "从国内真实城市中选出最匹配的一个目的地。要求：\n"  # 要真实城市
    "1. 从出发地乘所选交通方式可达（高铁优先 5 小时内）\n"  # 交通要可达
    "2. 匹配{season}的季节特征与旅行风格（如 culture→历史人文名城，food→美食之都）\n"  # 要匹配季节和风格
    "3. 按 schema 填写 city 与 reason 两个字段，不要输出多余文字"  # 只按结构返回
)  # 提示词写完了

async def _pick_destination(req: ExpressRequirement) -> DestinationPick | None:  # 用户没写目的地时，让模型选一个
    """没填目的地时，调一次模型直接选一个最合适的城市（不查知识库，3 秒左右）

    返回 city 和 reason；模型没按格式返回就返回 None，调用方交回状态机
    """
    season = {"3": "春季", "4": "春季", "5": "春季", "6": "夏季", "7": "夏季", "8": "夏季",  # 按月份算季节
              # 按月份算季节，接上一行
              "9": "秋季", "10": "秋季", "11": "秋季", "12": "冬季", "1": "冬季", "2": "冬季"}.get(
        req.departure_date[5:7], "")  # 取出发日期的月份
    llm = ChatTongyi(  # 建千问客户端
        model=settings.qwen_model_name,  # 用配置里的模型
        api_key=settings.dashscope_api_key,  # 用配置里的 key
        temperature=0.3,  # 温度略高一点，选目的地可以有点变化
    )  # 客户端参数配完了
    prompt = _PICK_DEST_PROMPT.format(  # 把信息填进提示词
        departure_city=req.departure_city, departure_date=req.departure_date,  # 出发地和日期
        travel_days=req.travel_days,  # 天数
        people=f"{req.adult_count}成人{req.children_count}儿童",  # 人数
        budget=req.budget_max or "不限", transport="/".join(req.transport_types) or "高铁",  # 预算和交通
        styles="、".join(req.travel_styles) or "不限", season=season,  # 风格和季节
    )  # 填完了
    # 和 extract_requirement 一样，用 with_structured_output 让模型按字段填
    structured = llm.with_structured_output(DestinationPick)
    try:  # 模型可能不按结构返回
        picked: DestinationPick = await structured.ainvoke(prompt)  # 调模型
    except Exception:  # 不合格
        # 记一条
        app_logger.warning("[express] 目的地自动选定失败：模型未给出合规结构", exc_info=True)
        return None  # 返回 None，走状态机
    city = (picked.city or "").strip()  # 取城市名
    # 再检查一下长度：schema 只管有没有这个字段，管不了填得对不对，
    # 模型偶尔会把"杭州（西湖、灵隐寺）"这种带括号的整串塞进 city
    if not city or len(city) > 10:
        app_logger.warning(f"[express] 目的地自动选定不合规: city={picked.city!r}")  # 记一条
        return None  # 不合规，走状态机
    picked.city = city  # 写回干净的城市名
    app_logger.info(f"[express] 自动选定目的地: {city}（{picked.reason}）")  # 记一条
    return picked  # 交回结果

# ============== 第 2 步：同时把要用的数据都查回来 ==============

def _iata(city: str) -> str:  # 城市名转机场码
    """城市名 → 机场三字码（searchFlightsByDepArr 的 dep/arr 要的就是它），查不到返回空字符串

    码表用 mcp_parsers._CITY_AIRPORT（和票价用的城市码是两张表）
    """
    from app.tools.mcp_parsers import _CITY_AIRPORT  # 机场码表
    name = (city or "").strip()  # 去掉首尾空白
    if not name:  # 空的
        return ""  # 返回空串
    for suffix in ("市", "地区", "自治州"):  # 常见的后缀
        if name.endswith(suffix) and len(name) > len(suffix):  # 带这个后缀
            name = name[: -len(suffix)]  # 去掉
            break  # 只去一次
    return _CITY_AIRPORT.get(name, "")  # 查表，查不到是空串


# ============== 多目的地的城市顺序 ==============


def _plan_cities(req: ExpressRequirement) -> list[str]:  # 要玩的城市，和状态机同一个算法
    """快速通道要游玩的城市，按顺序（和住宿那边用的是同一个函数）"""
    return ordered_play_cities(req.departure_city, req.destination)  # 调时间表模块

async def _collect_context(req: ExpressRequirement, stream) -> dict:  # 并发查交通、酒店、天气
    """同时查好快速通道要的数据：每一段交通、每座城的酒店和天气，哪一项失败都不影响别的

    多目的地时，去程、城与城之间、返程每一段都单独查；每座城的酒店、天气也单独查
    """
    from app.tools.mcp_parsers import _CITY_IATA, flight_price_args  # 放函数里 import
    # 放函数里 import
    from app.tools.mcp_tools import get_flight_tools, get_train_tools, get_hotel_tools, get_weather_tools

    # 先告诉用户开始查了
    stream.push(make_event(ROLE_ASSISTANT, "⚡ 已锁定需求，正在并行查询交通、酒店与天气…\n"))

    flight_tools = await get_flight_tools()  # 取航班工具
    train_tools = await get_train_tools()  # 取高铁工具
    hotel_tools = await get_hotel_tools()  # 取酒店工具
    weather_tools = await get_weather_tools()  # 取天气工具

    # 要坐的每一段交通和要去的城市（单目的地就是一座城、两段车）
    # 用 _plan_cities：目的地里也写了出发城市时，出发城市也算游玩地（比如北京本地玩完再去天津）
    cities = _plan_cities(req)
    legs = _build_legs(req.departure_city, cities)  # 算交通段
    app_logger.info(f"[express] 路段规划: cities={cities} legs={legs}")  # 记一条

    async def _safe(name: str, tool, kwargs: dict) -> str:  # 小函数：查一项，失败返回空串，不影响别的
        """查一项，出错了返回空字符串并记日志，不能因为一项失败把整个快速通道卡住"""
        if tool is None:  # 工具没有
            # 找不到工具一定要记日志，不然"航班查不到"在日志里完全看不出原因
            app_logger.warning(f"[express] {name} 未定位到工具，本次查询跳过（检查 _first 关键词）")
            return ""  # 返回空串
        try:  # 可能失败
            from app.tools.mcp_parsers import mcp_text  # 放函数里 import
            return mcp_text(await tool.ainvoke(kwargs))  # 调工具，统一成文字
        except Exception as e:  # 查失败了
            app_logger.warning(f"[express] {name} 查询失败降级: {e}")  # 记一条
            return ""  # 返回空串

    def _first(tools, keyword: str):  # 小函数：按名字关键词找工具
        """按关键词找第一个对上的工具（不分大小写；找不到返回 None，_safe 会跳过并记日志）

        两边都要转小写：MCP 给的工具名是驼峰（searchFlightsByDepArr），
        以前只把工具名转了小写、关键词还是驼峰，航班工具就永远找不到
        """
        key = keyword.lower()  # 转小写
        for t in tools:  # 每个工具
            if key in t.name.lower():  # 名字带这个词
                return t  # 交回工具
        return None  # 没找到

    jobs = {}  # 所有要并发的查询
    # 每段哪天坐和状态机那边一样算：去程是出发当天，城与城之间是到下一座城的第一天，返程是最后一天
    from app.core.trip_schedule import _leg_query_date
    _leg_state = {  # 借用状态机的日期算法，要造一个状态字典
        "user_requirement": {"departure_city": req.departure_city,  # 需求
                             "departure_date": req.departure_date,  # 出发日期
                             "travel_days": req.travel_days},  # 天数
        "selected_destination": req.destination,  # 目的地
    }  # 字典写完了
    _leg_names = [f"{a}→{b}" for a, b in legs]  # 段名
    leg_dates = [_leg_query_date(_leg_state, _leg_names, i) or req.departure_date  # 每段的查询日期，和状态机一模一样
                 for i in range(len(legs))]  # 每一段
    # 交通一段一段查，key 写成 "train_0"、"train_1" 这样
    if "train" in req.transport_types:
        t = _first(train_tools, "get-tickets")  # 找查票工具
        for i, (src, dst) in enumerate(legs):  # 每一段
            jobs[f"train_{i}"] = _safe(f"高铁{i}", t, {  # 加一个查询
                "date": leg_dates[i], "fromStation": src, "toStation": dst,  # 日期和起止站
            })  # 查询写完了
    if "flight" in req.transport_types:  # 勾了航班
        t = _first(flight_tools, "searchFlightsByDepArr")  # 找查航班的工具
        # searchFlightsByDepArr 查的是航班时刻，多数航线不带票价，
        # 所以再配一个查票价的工具，两个一起查
        pt = _first(flight_tools, "getFlightPriceByCities")
        # dep/arr 要传机场码（比如北京 PEK），航班卡片和直查也是这么传的。
        # 以前这里写成了 depcity/arrcity，快速通道的航班一直查不到。
        # 只有工具的参数里真的没有 dep/arr、只有 depcity/arrcity 时，才按它的参数名传
        _props = set((t.args_schema if t is not None and isinstance(t.args_schema, dict) else {})
                     .get("properties") or {})  # 工具声明的参数
        dep_key, arr_key = (("depcity", "arrcity")  # 按工具声明决定参数名
                            # 判断接上一行
                            if {"depcity", "arrcity"} <= _props and not {"dep", "arr"} <= _props
                            else ("dep", "arr"))  # 判断接上一行
        for i, (src, dst) in enumerate(legs):  # 每一段
            dep, arr = _iata(src), _iata(dst)   # 时刻表接口按机场查，要机场码
            if not (dep and arr):  # 没机场码
                # 城市没有收录机场码就别查了：传个空串过去一定是空结果，
                # 用户看到"没查到班次"，分不清是这条航线真没航班还是我们没查，
                # 所以直接跳过，并把缺码的城市记进日志
                missing = "、".join(c for c, code in ((src, dep), (dst, arr)) if not code)
                app_logger.warning(  # 记一条
                    f"[express] 航班段 {src}→{dst} 跳过：{missing} 不在 _CITY_AIRPORT 表里"  # 哪一段、缺什么
                    f"（searchFlightsByDepArr 要机场三字码，不收城市名）"  # 提示语接上一行
                )  # 日志写完了
                continue  # 跳过这段
            jobs[f"flight_{i}"] = _safe(f"航班{i}", t, {  # 加一个查询
                "date": leg_dates[i], dep_key: dep, arr_key: arr,  # 日期和机场码
            })  # 查询写完了
            if pt is not None:      # 票价查不到只是没有价格，航班照样留着
                # 票价接口要的是城市码（北京 BJS），和上面的机场码（北京 PEK）不是一回事，别混了
                cdep, carr = _CITY_IATA.get(src), _CITY_IATA.get(dst)
                # 有城市码才拼票价参数
                _pargs = flight_price_args(pt, leg_dates[i], cdep, carr) if cdep and carr else None
                if _pargs is not None:  # 拼得出
                    jobs[f"flightprice_{i}"] = _safe(f"航班价{i}", pt, _pargs)  # 加一个查询
                elif cdep and carr:  # 有城市码但参数对不上
                    # 记一条，这段价格留空
                    app_logger.warning(f"[express] 票价工具参数和录的样本对不上（{pt.name}），{src}→{dst} 价格留空")
                else:  # 没城市码
                    app_logger.info(  # 记一条
                        f"[express] 航班价 {src}→{dst} 跳过：城市码缺失（{cdep}/{carr}）"  # 哪一段
                    )  # 日志写完了
    # 酒店、天气每座城单独查，key 写成 "hotel_0"、"weather_1" 这样
    # 每座城哪天入住、哪天退房：全程的晚数平均分给每座城（_stay_nights），
    # 最后一座城在返程当天退房，一共 N-1 晚，和住宿卡片那边算法一样。
    # 以前每座城都按"出发日 + N-1 晚"去查，多城的时候晚数就重复算了
    nights_by_city = _stay_nights(req.travel_days, len(cities))
    try:  # 出发日期可能写错
        start = datetime.fromisoformat(req.departure_date[:10])  # 解析成日期
    except ValueError:  # 写错了
        start = None  # 当没有
        # 记一条
        app_logger.warning(f"[express] 出发日期不可解析，酒店按出发日查询: {req.departure_date!r}")
    offset = 0  # 从第几晚开始算
    last_out = max(req.travel_days - 1, 1)  # 最晚住到第几天
    # 查酒店的参数和住宿卡片共用 hotel_parser.build_args，人数、档位的取法也和 hotel_flow._segments 一样
    from app.capabilities.hotel_multi_segment.hotel_flow import _LEVEL_LABELS
    from app.capabilities.hotel_multi_segment.hotel_parser import build_args  # 放函数里 import
    hotel_tool = _first(hotel_tools, "searchhotels") or _first(hotel_tools, "find-hotels")  # 找酒店工具
    guests = max(1, req.adult_count + req.children_count)  # 总人数，至少 1 人
    level = _LEVEL_LABELS.get((req.accommodation_types or [""])[0], "经济型")  # 取档位，没填按经济型
    for i, city in enumerate(cities):  # 每座城
        night = nights_by_city[i] if i < len(nights_by_city) else 0  # 这座城住几晚
        cin, cout = offset, min(offset + night, last_out)  # 入住和退房是第几天
        offset += night  # 往后推这座城的晚数
        if cout > cin:          # 最后一座城当天到、当天走：不用住，酒店不查（天气照查）
            # 以前这里自己拼了一套参数（place/checkIn/stayNights/adultCount），少了 searchHotels 必填的
            # originQuery、placeType，日期也没放对地方，请求一发就被拒，
            # 快速通道的酒店于是总是只能给连锁品牌。顺便也按住宿档位筛了星级，和卡片那边选的候选一致
            jobs[f"hotel_{i}"] = _safe(f"酒店{i}", hotel_tool, build_args(
                hotel_tool, city,  # 工具和城市
                # 入住日期
                (start + timedelta(days=cin)).strftime("%Y-%m-%d") if start else req.departure_date,
                cout - cin, guests, level, 5,  # 晚数、人数、档位、最多 5 家
            ))  # 查询写完了
        # 查这座城的天气
        jobs[f"weather_{i}"] = _safe(f"天气{i}", _first(weather_tools, "get_weather_forecast"), {
            # 天气接口的 date 只支持未来 4 天，超了就返回空。所以不传日期，拿全部预报，后面再按日期挑
            "city": city,
        })  # 查询写完了

    # jobs 用字典：key 本身就写着是哪一段、哪座城，查完 zip 一下就能对上
    keys = list(jobs)
    # 所有查询同时发出去，只等最慢的那一个。_safe 已经把单个失败吞掉了，gather 不会整体失败
    results = await asyncio.gather(*jobs.values())
    ctx = dict(zip(keys, results))  # 查询名配上结果
    app_logger.info(f"[express] 并行收集完成: {[(k, len(v)) for k, v in ctx.items()]}")  # 记一条
    # 城市和交通段也一起返回，后面挑选和生成行程时还要用
    ctx["_cities"] = cities
    ctx["_legs"] = legs  # 也存到结果里
    return ctx  # 交回全部结果

# ============== 第 3 步：用规则挑出交通和酒店（纯代码，不用模型） ==============
from app.tools.mcp_parsers import _SEAT_ORDER  # 从 app.tools.mcp_parsers 拿 _SEAT_ORDER

def _seat_available(status: str) -> bool:  # 判断买不买得到
    """这个余票状态能不能买：直接用状态机那边的 ticket_available，两边判断一致"""
    from app.capabilities.train_multi_segment.train_agent_tool import ticket_available  # 放函数里 import
    return ticket_available(status)  # 和状态机同一个判断

def _pick_train(text: str, role: str = "out", seed: int = 0) -> dict | None:  # 按状态机的规则挑一趟车
    """从 12306 返回的原文里挑一趟：能买到票的车里按"历时 + 票价/10"加出发时段挑，挑法和状态机代选一样

    以前只在最早发车的 15 趟里挑，挑出过 00:07 出发的普快。现在全部车次都参加，规则见 base/selection.py
    """
    # 放在函数里 import，免得模块之间循环导入
    from app.tools.mcp_parsers import parse_ticket_rows
    from app.capabilities.train_multi_segment.train_agent_tool import train_score  # 放函数里 import
    from app.capabilities.base import duration_to_minutes   # 历时怎么解析，和状态机那边代选用的是同一个函数
    from app.capabilities.base.selection import pick  # 放函数里 import

    cands = []  # 候选放这
    for r in parse_ticket_rows(text):  # 解析出来的每趟车
        seats = r.get("seats") or {}  # 这趟车的座位
        # 席别按 _SEAT_ORDER 的顺序取第一个有数据的（一般是二等座）
        seat = next((k for k in _SEAT_ORDER if k in seats), None)
        if not seat or not _seat_available(seats[seat][0]):   # 只挑有票的，没票的整趟跳过
            continue  # 没座位跳过
        mins = duration_to_minutes(r.get("dur"))  # 历时换算成分钟
        price = float(seats[seat][1])  # 取票价
        # 记下这个候选
        cands.append({"no": r["code"], "dep": r["dep"], "arr": r["arr"], "mins": mins, "price": price,
                      "seat": seat, "score": train_score(mins, price)})   # 打分公式和状态机代选用同一个
    return pick(cands, lambda c: c["dep"], lambda c: c["score"], role, seed)  # 按时段和打分挑一个


# 按状态机的规则挑一班航班
def _pick_flight(text: str, price_text: str = "", role: str = "out", seed: int = 0) -> dict | None:
    """从航班查询结果里挑一班，解析不出来就返回 None

    时刻表不带票价，票价按航班号从票价接口对；挑法和状态机代选一样（飞行时间 + 票价 + 出发时段），
    价格不知道的排在有价格的后面，摘要里写"价格待定"
    """
    from app.tools.mcp_parsers import parse_flight_prices, parse_flight_rows  # 放函数里 import
    # 放函数里 import
    from app.capabilities.flight_multi_segment.flight_agent_tool import _duration, flight_score
    from app.capabilities.base import duration_to_minutes  # 放函数里 import
    from app.capabilities.base.selection import pick  # 放函数里 import

    by_flight, _lowest = parse_flight_prices(price_text) if price_text else ({}, 0.0)  # 解析票价
    rows = [{"flight_no": r["code"], "dep": r["dep"], "arr": r["arr"],  # 把航班整理成候选
             "price": float(by_flight.get(r["code"].upper()) or 0)}  # 按航班号对价格
            for r in parse_flight_rows(text) if r.get("code")]  # 只要有航班号的
    return pick(rows, lambda r: r["dep"],  # 按时段和打分挑一个
                # 打分和状态机一样
                lambda r: flight_score(duration_to_minutes(_duration(r["dep"], r["arr"])), r["price"]), role, seed)


def _pick_hotel(text: str) -> dict | None:  # 按状态机的规则挑一家酒店
    """从酒店结果里挑一家，挑法和状态机代选一样（hotel_agent_tool.hotel_rank）

    解析用 mcp_parsers.parse_hotel_rows（和住宿卡片同一份）。以前这里自己从"约1,414CNY/晚"里往前抠数字，
    价格过千时逗号一挡只抠到 414，五星酒店被当成几百块一晚，挑"最便宜"和算预算都错
    """
    # 放函数里 import
    from app.capabilities.hotel_multi_segment.hotel_agent_tool import _MIN_HOTEL_PRICE, hotel_rank
    from app.capabilities.hotel_multi_segment.hotel_parser import hotels_from_raw  # 放函数里 import
    # 和住宿卡片同一个入口（先按样本格式，取不到走兼容解析）。这里不知道住几晚，按 1 晚传：
    # 只有兼容解析碰到"只给总价、不给每晚价"的返回时，每晚价会按总价算偏高
    hotels = [{"name": h.hotelName, "price": h.pricePerNight, "score": h.starRating, "address": h.address}
              for h in hotels_from_raw(text, 1, 100) if h.pricePerNight]  # 只要有价格的
    valid = [h for h in hotels if h["price"] >= _MIN_HOTEL_PRICE]  # 接口偶尔会返回"14元/晚"这种不真实的价格
    if not valid:  # 一家都没有
        return None  # 返回 None
    return min(valid, key=lambda h: hotel_rank(h["price"], h["score"]))  # 按状态机的排序取最靠前的

def _pick_weather(text: str, date: str) -> str:  # 取出发日那天的天气
    """从高德天气预报里挑出发那天的，没有就用第一条"""
    try:  # 可能解析失败
        casts = json.loads(text).get("casts", [])  # 取逐日预报
        c = next((x for x in casts if x.get("date") == date), casts[0] if casts else None)  # 优先那一天，没有就第一天
        # 写成 低温~高温，和天气直查、目的地天气块一样
        return f"{c['dayweather']} {c.get('nighttemp')}~{c.get('daytemp')}°C" if c else ""
    except Exception:  # 解析失败
        return ""  # 返回空串

# 住宿档位给人看的名字（摘要里用；hotel_flow._LEVEL_LABELS 那份是查酒店用的关键词，不是一回事）
_ACCOMMODATION_LABELS = {"star_hotel": "星级酒店", "economy_hotel": "经济酒店", "hostel": "特色民宿", "youth_hostel": "青年旅社"}


def _fallback_hotel_brands(hotel_preferences: list[str] | None) -> str:  # 酒店查不到时给几个品牌名
    """酒店查不到报价时，按住宿档位列几个连锁品牌。品牌表在 hotel_parser._BRANDS"""
    from app.capabilities.hotel_multi_segment.hotel_parser import _BRANDS as _COMMON_HOTELS  # 放函数里 import
    # 只认表里有的类型，没填按经济型
    types = [t for t in (hotel_preferences or []) if t in _COMMON_HOTELS] or ["economy_hotel"]
    return "、".join(_COMMON_HOTELS[types[0]][:3])  # 取前 3 个品牌


def _drive_only(req: ExpressRequirement) -> bool:  # 是不是只选了自驾
    """勾了自驾、没勾高铁和航班：快速通道这种情况下不会发起任何交通查询"""
    types = set(req.transport_types or [])  # 勾的交通方式
    return "driving" in types and not (types & {"train", "flight"})  # 有自驾，又没有高铁和航班

def _select_choices(req: ExpressRequirement, ctx: dict) -> dict:  # 按规则挑好交通、酒店、天气
    """用规则把每段交通、每座城的酒店、餐饮一次挑好，返回挑选结果和给用户看的摘要"""
    cities = ctx.get("_cities") or _split_cities(req.destination)  # 城市，ctx 里有就用
    legs = ctx.get("_legs") or _build_legs(req.departure_city, cities)  # 交通段，ctx 里有就用
    # 餐饮偏好，没填给默认值
    food = req.food_preferences or (["specialty", "local"] if "food" in req.travel_styles else ["local", "specialty"])

    from app.capabilities.base.selection import leg_role, seed_of  # 放函数里 import
    transports = []          # 查到了的交通，算预算用
    leg_results = []         # 每一段的结果都记下来，没查到的也记
    for i, (src, dst) in enumerate(legs):  # 每一段
        # 交通按用户勾选的顺序挑（transport_types 的顺序就是用户的偏好），不写死高铁优先：
        # 一种一种试，用第一个有结果的。查询那边只给勾了的方式发了请求，没勾的自然没有结果
        picked = None
        for mode in req.transport_types:  # 按勾选顺序试每种交通
            # 去程上午、返程下午到晚上、中间换城上午到中午；随机种子按出发日和这一段算，同一单每次挑的一样
            _role, _seed = leg_role(i, len(legs)), seed_of(req.departure_date, src, dst)
            if mode == "train":  # 高铁
                t = _pick_train(ctx.get(f"train_{i}", ""), _role, _seed)  # 挑一趟
                if t:  # 挑到了
                    picked = {"type": "train", **t}  # 记下来
            elif mode == "flight":  # 航班
                # 挑一班
                f = _pick_flight(ctx.get(f"flight_{i}", ""), ctx.get(f"flightprice_{i}", ""), _role, _seed)
                if f:  # 挑到了
                    picked = {"type": "flight", **f}  # 记下来
            if picked:  # 挑到了
                break  # 后面的方式不用试了
        if picked:  # 这段有结果
            picks = dict(picked)  # 复制一份
            picks["src"], picks["dst"] = src, dst  # 记下起止站
            transports.append(picks)  # 加进交通列表
            leg_results.append(("ok", src, dst, picks))  # 记下这段成功了
        else:  # 这段没结果
            leg_results.append(("miss", src, dst, None))  # 记下这段没查到

    hotels = []  # 选好的酒店
    hotel_results = []       # 每座城的酒店结果，没查到的用连锁品牌代替
    for i, city in enumerate(cities):  # 每座城
        h = _pick_hotel(ctx.get(f"hotel_{i}", ""))  # 挑一家
        if h:  # 挑到了
            buildings = dict(h)  # 复制一份
            buildings["city"] = city  # 记下城市
            hotels.append(buildings)  # 加进酒店列表
            hotel_results.append(("ok", city, buildings))  # 记下这座城成功了
        else:  # 没挑到
            hotel_results.append(("fallback", city, None))  # 记下走品牌兜底

    weathers = {}  # 每座城的天气
    for i, city in enumerate(cities):  # 每座城
        w = _pick_weather(ctx.get(f"weather_{i}", ""), req.departure_date)  # 取出发日的天气
        if w:  # 有
            weathers[city] = w  # 记下来

    sel = {  # 打包挑选结果
        "transports": transports,  # 选好的交通
        "hotels": hotels,  # 选好的酒店
        "food": food,  # 餐饮偏好
        "weathers": weathers,  # 天气
        "cities": cities,  # 城市
        "total_legs": len(legs),  # 一共几段
        "leg_results": leg_results,  # 每段的结果
        "hotel_results": hotel_results  # 每座城的结果
    }  # 字典写完了

    def _seat_of(i: int, pk: dict) -> str:  # 小函数：查这趟车选的座位
        """代选的那趟车实际是按哪个席别取的价。_pick_train 只返回了票价，这里按车次 + 发车时刻回原文里查席别；
        以前写死成"二等座"，普速车取的其实是硬座价，摘要里也照样写二等座
        """
        from app.tools.mcp_parsers import parse_ticket_rows  # 放函数里 import
        for r in parse_ticket_rows(ctx.get(f"train_{i}", "")):  # 再解析一次原文
            if r["code"] == pk["no"] and r["dep"] == pk["dep"]:  # 找到这趟车
                return next((k for k in _SEAT_ORDER if k in (r.get("seats") or {})), "")  # 按优先顺序取座位
        return ""  # 找不到

    lines = []  # 下面拼给用户看的摘要
    # 交通摘要，按段的顺序写，没查到的段也写一句
    for i, (kind, src, dst, pk) in enumerate(leg_results):
        if kind == "ok" and pk["type"] == "train":  # 这段是高铁
            # 写一行
            lines.append(f"🚄 交通{i+1}（{src}→{dst}）：{pk['no']} 次 {pk['dep']}出发（历时{pk['mins']//60}小时{pk['mins']%60:02d}分，{_seat_of(i, pk)}{pk['price']:.0f}元）")
        elif kind == "ok":  # 这段是航班
            price_txt = f"{pk['price']:.0f}元" if pk["price"] else "价格待定"  # 有价写价，没价写待定
            dep_txt = f"{pk['dep']}出发，" if pk.get("dep") else ""  # 有时间写时间
            # 写一行
            lines.append(f"✈️ 交通{i+1}（{src}→{dst}）：{pk.get('flight_no','航班')} {dep_txt}{price_txt}")
        elif _drive_only(req):  # 只选了自驾
            # 快速通道只查高铁和航班。只勾了自驾的话根本没去查，不能说成"没查到班次"。
            # 自驾以后是在这里补查高德，还是交回状态机，还没定，先把话说准确
            lines.append(f"🚗 交通{i+1}（{src}→{dst}）：快速通道暂不查询自驾路线，费用按估算计入")
        else:  # 这段没查到
            # 照实写
            lines.append(f"🚄 交通{i+1}（{src}→{dst}）：未查询到实时班次（可到站现买或改期，费用按估算计入）")

    # 酒店摘要，没有真实报价就写连锁品牌
    for kind, city, h in hotel_results:
        if kind == "ok":  # 这座城有酒店
            # 写一行
            lines.append(f"🏨 {city}酒店：{h['name']}（{h['price']:.0f}元/晚，评分{h['score']}）")
        else:  # 走品牌兜底
            # 品牌是按用户选的住宿档位给的，前面的档位说明也要跟着写对。以前一律写"经济连锁"，
            # 选了星级酒店的用户会看到"经济连锁（希尔顿、万豪、洲际等）"
            _lv = next((t for t in (req.accommodation_types or []) if t in _ACCOMMODATION_LABELS), "economy_hotel")
            # 写一行
            lines.append(f"🏨 {city}住宿：{_ACCOMMODATION_LABELS[_lv]}（{_fallback_hotel_brands(req.accommodation_types)}等，到店择优选同档位）")

    # 写餐饮偏好
    lines.append("🍽️ 餐饮偏好：" + "、".join({"specialty": "特色美食", "chain": "连锁快餐", "local": "本地小吃"}[f] for f in food))
    for city, w in weathers.items():  # 每座城的天气
        lines.append(f"🌤️ {city}出发日天气：{w}")  # 写一行

    sel["summary"] = "\n".join(lines) if lines else "未查询到实时数据，正在按常识安排…"  # 拼成摘要
    app_logger.info(f"[express] 规则选定完成: {sel['summary'][:100]}...")  # 记一条
    return sel  # 交回挑选结果

# ============== 第 4 步：让模型交一份结构化行程，预算由代码算 ==============

_ITIN_PROMPT = (  # 写逐日行程的提示词
    "你是行程规划专家。根据已锁定的信息生成逐日行程，这是全流程唯一的长输出。\n"  # 告诉模型这是唯一的长输出
    "已锁定信息：\n{info}\n\n"  # 已经定下来的信息
    "硬规则：\n"  # 下面是硬规则
    "1. 全程正好 {days} 天，day 字段从 1 连续编号到 {days}，不重不漏\n"  # 天数不能错
    # 四个时段都要写
    "2. 每天四个时段 morning / noon / afternoon / evening 都要有内容（交通日按资料里「交通日」那几行写，在路上的时段空着；城际班次那一条由系统写，你不要写），"
    "上午、下午各 2 条，中午、晚上各 1~2 条，"  # 每个时段写几条
    # 每条写什么、写多长
    "每条不少于 15 字、建议写到 60~120 字：时间/地点 + 怎么玩或看点 + 价格或耗时（原样显示在正文和行程清单里）；要去的景点、店名写在「」里，如「故宫博物院」\n"
    "3. 每天至少 1 条 tips（预约/门票/交通接驳/避坑）\n"  # 每天至少一条小贴士
    # 最后一天要有返程
    "4. 最后一天必须包含返程，写在返程班次出发时刻所在的时段；返程之后的时段留空（空列表），"
    "不要再安排返程之后的活动\n"  # 提示词接上一行
    "5. 餐饮遵循偏好：{food}；多类型每类都体现，特色美食给具体店名\n"  # 餐饮要符合偏好
    "6. [多目的地] 若 {cities} 有多个城市，city 字段写当天所在城市，"  # 多目的地的要求
    "按已锁定的交通路段在对应日期标明转场；不得漏掉任一城市\n"  # 提示词接上一行
    "7. 严禁散文描写、历史科普、客套话\n"  # 不要废话
    "8. **只按 schema 提交结构化数据**：正文由系统按你提交的结构渲染，"  # 只提交结构化数据
    "不要自己写 Markdown 正文、不要写预算表、不要写开场白"  # 提示词接上一行
)  # 提示词写完了


def _day_cities(req: ExpressRequirement) -> list[str]:  # 算每一天在哪座城
    """每天在哪座城市（第 1 天到第 N 天），和住宿、车票日期用的是同一套算法"""
    nodes = _plan_cities(req)  # 要玩的城市
    if not nodes or req.travel_days <= 0:  # 算不出
        return []  # 返回空列表
    out: list[str] = []  # 结果放这
    for node, night in zip(nodes, _stay_nights(req.travel_days, len(nodes))):  # 每座城配上住几晚
        out.extend([node] * night)  # 住几晚就占几天
    return out  # 交回每天的城市

def _log_itinerary_call(res, seconds: float) -> str:  # 记一下这次模型调用的情况
    """记一行：逐日行程这次模型调用花了多久、写了多少，返回 finish_reason（拿不到是 "?"）

    以前 app.log 里只有"开始生成"和"结构就绪"两个时间点，中间等了 3 分钟也分不清是哪种慢。现在看这一行：
    参数字数正常、每秒字数很低 → 接口慢或被重试；参数字数特别多 → 写长了；finish_reason=length → 写到 max_tokens 被截断
    """
    calls = getattr(res, "tool_calls", None) or []  # 模型的工具调用
    if calls:  # 有正常的调用
        chars = len(json.dumps(calls[0].get("args") or {}, ensure_ascii=False))  # 数参数字数
    else:   # 参数不是合法 JSON 时 LangChain 放进 invalid_tool_calls，原文是字符串
        # 参数坏了也数一下
        chars = sum(len(c.get("args") or "") for c in (getattr(res, "invalid_tool_calls", None) or []))
    usage = getattr(res, "usage_metadata", None) or {}  # token 用量
    finish = (getattr(res, "response_metadata", None) or {}).get("finish_reason", "?")  # 结束原因
    rate = chars / seconds if seconds > 0 else 0  # 每秒多少字
    app_logger.info(  # 记一条
        # 耗时、字数、速度
        f"[express] 逐日行程模型调用：{seconds:.1f} 秒，参数 {chars} 字（{rate:.0f} 字/秒），"
        f"输出 {usage.get('output_tokens', '?')} token，finish_reason={finish}"  # token 和结束原因
    )  # 日志写完了
    return finish  # 交回结束原因


from pydantic import ValidationError  # 校验失败的异常
# 源码把这行导入放在文件中间，前面几片的函数也靠它
from app.core.trip_schedule import _build_legs, _split_cities, _stay_nights, ordered_play_cities
# 生成逐日行程：唯一要等模型长输出的一步
async def _generate_itinerary(req: ExpressRequirement, sel: dict, stream) -> list[dict] | None:
    """调一次模型，让它交一份结构化的逐日行程，正文由代码拼

    返回检查过的逐日行程（list[dict]）；拿不到合格的就返回 None，调用方交回状态机
    """
    # 游玩城市按计划的城市来（包括在出发城市本地玩），
    # 再加上选到了酒店的城市，保证某座城酒店没查到也不会少了那座城的游玩日
    plan_cities = _plan_cities(req)
    # 有酒店就按酒店的城市，加上要玩的城市
    cities = _plan_cities(req) if not sel["hotels"] else \
        list(dict.fromkeys([h["city"] for h in sel["hotels"]] + plan_cities))
    # 交通按段、酒店和天气按城，拼进给模型的资料里（单目的地就是一段、一城）
    # 交通要用 leg_results（没查到的段也在里面）拼出完整路线。以前只拼查到的段，缺了中间一段（比如上海→天津），
    # 模型就会自己脑补怎么转场，还会把返程车次安到错的那一段上
    leg_results = sel.get("leg_results")
    if leg_results:  # 有每段的结果
        parts = []  # 每段的文字
        for kind, src, dst, pk in leg_results:  # 每一段
            if kind == "ok":  # 这段有结果
                code = pk["no"] if pk["type"] == "train" else pk.get("flight_no", "")  # 取车次或航班号
                parts.append(f"{src}→{dst}{code}")  # 写起止站和车次
            else:  # 这段没结果
                # 只勾了自驾时要告诉模型这段是开车，不然它看到"班次未查到"会去安排火车
                parts.append(f"{src}→{dst}(自驾，路线未查询，按常识安排该段)" if _drive_only(req)
                             else f"{src}→{dst}(实时班次未查到，按常识安排该段)")  # 提示语接上一行
        transport_line = "；".join(parts)  # 用分号连起来
    elif sel["transports"]:  # 只有交通列表
        transport_line = "；".join(  # 连起来
            # 每段写起止站和车次
            f"{tr['src']}→{tr['dst']}{tr['no'] if tr['type']=='train' else tr.get('flight_no','')}"
            for tr in sel["transports"])  # 每一段
    else:  # 都没有
        transport_line = "未查询到实时班次，按常识安排往返交通"  # 写按常识安排
    if sel["hotels"]:  # 有酒店
        hotel_line = "；".join(  # 连起来
            f"{h['city']}:{h['name']}({h['price']:.0f}元/晚)" for h in sel["hotels"])  # 城市、酒店、价格
    else:  # 没酒店
        hotel_line = "未查询到实时酒店，按经济型预算合理安排（到店再定）"  # 写到店再定
    weather_line = "；".join(f"{c}:{w}" for c, w in sel["weathers"].items()) or "未知"  # 天气连起来，没有写未知
    # 交通日几点走几点到，和状态机同一套：拼一份和状态机一样的状态，交给 trip_schedule.day_frames 算
    from app.core.trip_schedule import day_frames
    from app.tools.itinerary_tools import frame_prompt_lines  # 放函数里 import
    frames = day_frames({  # 算交通日的时段安排
        # 需求
        "user_requirement": {"departure_city": req.departure_city, "departure_date": req.departure_date,
                             "travel_days": req.travel_days},  # 天数
        "selected_destination": req.destination,  # 目的地
        "leg_selections": _confirmed_texts(req, sel)["leg_selections"],  # 已选的班次
    })  # 字典写完了
    frame_lines = frame_prompt_lines(frames, req.departure_city)  # 翻成给模型看的几行
    info = (  # 把信息拼成一段
        f"- 目的地：{req.destination}｜出发：{req.departure_date}｜{req.travel_days}天｜"  # 目的地、出发日期、天数
        # 人数和预算
        f"{req.adult_count}成人{req.children_count}儿童｜预算人均≤{req.budget_max or '不限'}元\n"
        f"- 交通：{transport_line}\n"  # 交通
        # 有交通日才写
        + (("- 交通日：\n" + "\n".join(f"  {x}" for x in frame_lines) + "\n") if frame_lines else "")
        + f"- 酒店：{hotel_line}\n"  # 酒店
        f"- 天气：{weather_line}｜风格：{req.travel_styles}"  # 天气和风格
    )  # 拼完了
    city_seq = "、".join(cities) if len(cities) > 1 else "无（单一目的地）"  # 多城才写城市顺序
    prompt = _ITIN_PROMPT.format(  # 填进提示词
        info=info, days=req.travel_days, cities=city_seq,  # 信息、天数、城市
        # 餐饮偏好翻成中文
        food="、".join({"specialty": "特色美食", "chain": "连锁快餐", "local": "本地小吃"}[f]
                       for f in sel["food"]))  # 每种偏好
    # 和状态机交行程用同一个客户端（llm_factory.get_qwen_llm：OpenAI 兼容端点、流式，temperature、max_tokens 都带上）。
    # 以前这里用 ChatTongyi（DashScope 原生 SDK、非流式）：temperature 被静默丢掉，不带 max_tokens，
    # 遇到 429/5xx 会把整份行程从头重写，最多 10 次，重试只打到标准 logging，app.log 里看不到。
    # 实测一单 4 天行程这一步等了 186 秒，状态机同样的活 30~60 秒
    llm = get_qwen_llm()
    stream.push(make_event(ROLE_ASSISTANT, "\n📝 正在生成逐日行程…\n"))  # 告诉用户开始写行程了
    # 逐日行程的结构全项目只有一份：直接用 itinerary_tools 里的 ItineraryBody 和整理函数，
    # 快速通道和状态机不会各写一套
    from app.tools.itinerary_tools import (ItineraryBody, _apply_frames, _drop_off_route, _fill_day_cities,
                                           # 放函数里 import，接上一行
                                           _normalize_itinerary_days, _off_route, observe_item_chars, record_fixes)

    # stream_usage：兼容端点默认不回 token 数，要显式要，下面那行耗时日志里才有输出 token
    bound = llm.bind_tools(
        [ItineraryBody],  # 把结构当工具传给模型
        tool_choice={"type": "function", "function": {"name": "ItineraryBody"}},  # 强制调这个工具，模型只能按结构交
        stream_usage=True,  # 流式时也要拿到 token 用量
    )  # 绑定写完了
    t0 = time.monotonic()  # 开始计时
    try:  # 调用可能失败
        res = await bound.ainvoke(prompt)  # 调模型
        # 取模型交的逐日行程
        raw_days = list((res.tool_calls[0]["args"] if res.tool_calls else {}).get("days") or [])
    except Exception:  # 调用失败
        # 记一条
        app_logger.warning(f"[express] 逐日行程结构化调用失败（{time.monotonic() - t0:.1f} 秒）", exc_info=True)
        return None  # 返回 None，走状态机
    if _log_itinerary_call(res, time.monotonic() - t0) == "length":  # 写到上限被截断了
        # 流式时 LangChain 会把半截的参数 JSON 补齐成能解析的样子，后面几天、几个时段就只剩代码补的"自由安排"。
        # 这种不收，交回状态机（以前 ChatTongyi 非流式，半截 JSON 解析不了，也是交回状态机）
        app_logger.warning("[express] 逐日行程写到 max_tokens 被截断，交回状态机")
        return None  # 后面几天缺内容，不收，走状态机
    if not raw_days:  # 没交行程
        app_logger.warning("[express] 模型未返回逐日行程结构（无 tool_calls）")  # 记一条
        return None  # 返回 None，走状态机
    # 模型交的行程有缺口（天数、时段、返程），由代码补齐，不让模型整份重写。
    # 返程的口径和状态机（itinerary_tools._itinerary_context / _back_hint）一样：返程车次号、按出发时刻放时段、本地游玩。
    # 以前这里只传一句固定的"傍晚…返程"：返程是早上的车也补在晚上；没传车次号，"乘 G2 回北京"这类写法认不出是返程
    from app.tools.itinerary_tools import _LEG_HEAD_RE, _slot_of_leg
    leg_results = sel.get("leg_results") or []  # 每段的结果
    last = leg_results[-1] if leg_results else None  # 最后一段
    back_leg = ""  # 返程文字，默认没有
    if last and last[0] == "ok" and last[2] == req.departure_city:  # 最后一段有结果，而且回到出发地
        _code = last[3].get("no") or last[3].get("flight_no") or ""  # 取车次或航班号
        # 拼成班次文字
        back_leg = f"{_code} {last[3].get('dep', '')}-{last[3].get('arr', '')}" if _code else ""
    _m = _LEG_HEAD_RE.match(back_leg)  # 抠返程车次
    ctx = {"travel_days": req.travel_days, "home": req.departure_city,  # 校验要用的上下文
           # 返程车次和是否本地
           "return_code": _m.group(1) if _m else "", "local": not (leg_results or sel["transports"]),
           "frames": frames}  # 交通日信息
    # 路线外的城市和状态机同一套检查（itinerary_tools._off_route）。这里只调一次模型，没有退回重写，直接删
    day_cities = _day_cities(req)
    raw_days, off_fixes = _drop_off_route(  # 删掉路线外的条目
        # 按路线检查
        raw_days, _off_route(raw_days, day_cities, frames, req.departure_city, req.travel_days), day_cities)
    raw_days = _fill_day_cities(raw_days, day_cities)  # 城市写错的改回来
    raw_days, frame_fixes = _apply_frames(raw_days, frames, req.departure_city)  # 按时刻修正交通日
    observe_item_chars(raw_days)  # 记一下每条的字数
    # 返程那一条的默认写法
    back = f"按已确认班次返程（{back_leg}）" if back_leg else f"傍晚返程回到{req.departure_city}"
    fixed, fixes = _normalize_itinerary_days(  # 修整：缺的补、多的删
        raw_days, req.travel_days, back_text=back, cities=day_cities, home=ctx["home"],  # 返程文字、城市、出发地
        # 返程车次、时段、是否本地
        return_code=ctx["return_code"], back_slot=_slot_of_leg(back_leg), local=ctx["local"], frames=frames)
    fixes = off_fixes + frame_fixes + fixes  # 所有改动合起来
    try:  # 校验可能不过
        body = ItineraryBody.model_validate({"days": fixed}, context=ctx)  # 按状态机同一套规则校验
    except ValidationError as exc:  # 还是不过
        # 补完还是不合格，就放弃快速通道，交回状态机。不会回头去解析模型写的正文
        app_logger.warning(f"[express] 逐日行程归一后仍未通过校验：{exc.errors()[:2]}")
        return None  # 返回 None，走状态机
    if fixes:  # 有改动
        app_logger.warning(  # 记一条
            # 改了几处
            f"[express] 已按 {req.travel_days} 天规范化 {len(fixes)} 处：{'；'.join(fixes[:6])}")
        record_fixes(fixes)  # 记指标
    days_out = [d.model_dump() for d in body.days]  # 转成普通字典
    app_logger.info(f"[express] 逐日行程结构就绪：{len(days_out)} 天（末日含返程）")  # 记一条
    return days_out  # 交回逐日行程


def _build_budget(req: ExpressRequirement, sel: dict) -> tuple[str, dict]:  # 算预算：口径和预算工具一样
    """用代码算预算、拼预算表，算法和 summarize_budget_tool 一样，不让模型复述数字

    返回 (给人看的文字, 结构化明细)。明细的字段和 state.BudgetBreakdown 一样，要写进状态机的 budget
    """
    import math  # 向上取整要用
    people = req.adult_count + req.children_count  # 总人数
    days, nights = req.travel_days, max(req.travel_days - 1, 1)  # 天数和晚数
    rooms = max(math.ceil(people / 2), 1)  # 两人一间

    cities = sel.get("cities") or _split_cities(req.destination)  # 城市
    total_legs = sel.get("total_legs") or len(_build_legs(req.departure_city, cities))  # 一共几段

    # 交通费：真实票价加起来，没查到价的段按查到的段的平均价估
    leg_prices = [tr["price"] for tr in sel["transports"] if tr["price"] > 0]
    if leg_prices:  # 有查到票价
        avg_leg = sum(leg_prices) / len(leg_prices)  # 平均票价
        transport_price = sum(leg_prices) + avg_leg * max(total_legs - len(leg_prices), 0)  # 已知票价加上没查到的按均价算
    else:  # 一段票价都没有
        transport_price = 500 * max(total_legs, 1)  # 每段按 500 元估
    transport_cost = transport_price * people  # 乘人数

    # 住宿费：每座城的每晚价 × 这座城实际住的晚数（和状态机 summarize_budget_tool 同一个函数），没有数据按 300 元/晚估
    from app.core.trip_schedule import stay_cost_per_room
    city_prices = [h["price"] for h in sel["hotels"]]  # 每座城的房价
    _stay = stay_cost_per_room(req.departure_city, req.destination, days,  # 按每站实际付几晚算房费
                               {h["city"]: h["price"] for h in sel["hotels"]})  # 各城房价
    accommodation_cost = _stay * rooms if _stay else 300 * nights * rooms  # 有实际房费就用，否则每晚 300 元估
    hotel_price = accommodation_cost / (nights * rooms)      # 表里写的"各城均价"按晚数加权，和总价对得上

    food_cost = 150 * days * people  # 餐饮按每人每天 150 元
    attractions_cost = 200 * days * people  # 门票按每人每天 200 元
    misc_cost = 100 * days * people  # 杂费按每人每天 100 元

    total = transport_cost + accommodation_cost + food_cost + attractions_cost + misc_cost  # 五项加总
    per_person = total / people if people else total  # 人均；防止人数是 0

    if req.budget_max > 0:  # 有预算上限
        # 给出结论
        verdict = "人均未超预算" if per_person <= req.budget_max else "人均超预算（建议下调住宿档位或减天数）"
    else:  # 没填上限
        verdict = "未提供预算上限，仅作参考"  # 只作参考

    missing_legs = max(total_legs - len(leg_prices), 0)  # 几段没查到票价
    if not leg_prices:  # 一段都没有
        transport_detail = f"{total_legs} 段按常识估算"  # 照实写
    elif missing_legs:  # 只缺几段
        # 照实写
        transport_detail = f"{len(leg_prices)}/{total_legs} 段实时票价，{missing_legs} 段按均价估算"
    else:  # 都有
        transport_detail = f"{total_legs} 段 × 各段票价"  # 照实写

    hotel_detail = (f"各城均价 {hotel_price:.0f} 元"  # 有房价的说法
                    # 没房价的说法
                    if city_prices else f"各城估算 {hotel_price:.0f} 元/晚（实时房价不可用）")

    text = (  # 拼预算表
        # 总览
        f"### 预算明细（{people} 人 / {nights} 晚 / {rooms} 间房 / {len(cities) or 1} 城）\n"
        # 交通费
        f"- **交通费用**：{transport_cost:.2f} 元（人均 {transport_price:.0f} 元，{transport_detail}）\n"
        # 住宿费
        f"- **住宿费用**：{accommodation_cost:.2f} 元（{rooms} 间 × {nights} 晚 × {hotel_detail}）\n"
        f"- **餐饮费用**：{food_cost:.2f} 元（150元/人/天）\n"  # 餐饮费
        f"- **景点门票**：{attractions_cost:.2f} 元（按 200元/人/天 估算）\n"  # 门票费
        f"- **其他杂费**：{misc_cost:.2f} 元\n"  # 杂费
        f"**总计：{total:.2f} 元（{people} 人总价）｜人均：{per_person:.2f} 元**\n"  # 总价和人均
        f"预算结论：{verdict}"  # 结论
    )  # 预算表写完了
    # 结构化的明细（字段和 state.BudgetBreakdown 一样），sync_express_state 要写进状态机
    breakdown = {
        "transport": transport_cost,  # 交通费
        "accommodation": accommodation_cost,  # 住宿费
        "food": food_cost,  # 餐饮费
        "attractions": attractions_cost,  # 门票费
        "misc": misc_cost,  # 杂费
        "total": total,  # 总价
    }  # 字典写完了
    return text, breakdown  # 同时交回文字和明细

async def run_express_planning(req: ExpressRequirement, stream):  # 快速通道主入口：一次请求做完整份规划
    """快速通道主流程：查数据 → 挑选 → 生成行程 → 算预算，返回 (回复全文, 逐日行程, 要写进状态机的内容)

    最后一项里有 sel、breakdown、itinerary_body，调用方生成完清单以后一次写进状态机。
    写状态机不放在这里做：要和清单的结果一起写一次，分两次写会报 Ambiguous update。
    没填目的地时，先让模型自动选一个（不查知识库）；选不出来返回 None，交回状态机
    """
    if not req.destination:  # 没写目的地
        picked = await _pick_destination(req)  # 让模型选一个
        if not picked:  # 没选出来
            app_logger.warning("[express] 目的地自动选定失败，回落状态机")  # 记一条
            return None, None, None  # 返回 None，走状态机
        req.destination, reason = picked.city, picked.reason  # 记下目的地和理由
        stream.push(make_event(  # 告诉用户选了哪里
            ROLE_ASSISTANT, f"🏛️ 已为您选定目的地：{req.destination}（{reason}）\n\n"))  # 提示语

    stream.push(make_event(ROLE_ASSISTANT, "🚀 已识别自动确认需求，启用极速规划模式\n"))  # 告诉用户开始了

    # 多目的地的天数不够（少于 城市数 × 2）时，自动加到够，并告诉用户。单目的地不受影响
    # 下限只认 trip_schedule.day_floor（状态机的提醒、确认目的地、交行程都用它）。
    # 快速通道是"全程交给 AI"，所以不够就直接加到够；状态机是请用户决定
    from app.core.trip_schedule import day_floor
    _cities, _needed = day_floor(req.departure_city, req.destination)  # 算多城的天数下限
    if _needed:  # 有下限
        if req.travel_days < _needed:  # 天数不够
            _old_days = req.travel_days  # 记下原来的天数
            req.travel_days = _needed  # 自动加到够
            stream.push(make_event(ROLE_ASSISTANT,  # 告诉用户调整了
                # 提示语
                f"📅 由于您选择的是 {_old_days} 天，多目的地行程时间比较紧凑，已为您调整到 {_needed} 天\n\n"))

    ctx = await _collect_context(req, stream)  # 并发查数据
    sel = _select_choices(req, ctx)  # 按规则挑
    stream.push(make_event(ROLE_ASSISTANT, f"\n{sel['summary']}\n\n"))  # 把挑选结果告诉用户

    days = await _generate_itinerary(req, sel, stream)  # 生成逐日行程
    if not days:  # 没拿到合格的
        # 没拿到逐日行程，就绝不单独发预算（不然用户只看到"正在生成逐日行程…"，接着就跳到了预算）
        # 交回状态机：调用方会处理返回 None 的情况，状态机的行程步也会强制模型先交行程
        app_logger.warning("[express] 逐日行程生成失败，放弃快速通道，回落状态机")
        return None, None, None  # 返回 None，走状态机
    budget, breakdown = _build_budget(req, sel)  # 算预算

    # 用代码把逐日行程拼成文字发给前端
    from app.services.itinerary_render import _push_rendered, _render_itinerary_body
    body = _render_itinerary_body(  # 代码拼正文
        days or [],  # 逐日行程
        {},  # 预算单独发，这里不传
        {  # 需求
            "adult_count": req.adult_count,  # 成人数
            "children_count": req.children_count,  # 儿童数
            "budget_max": req.budget_max,  # 预算上限
        },  # 字典写完了
    )  # 调用写完了
    if body:  # 拼出来了
        await _push_rendered(stream, f"\n\n{body}")  # 按字速发出去

    stream.push(make_event(ROLE_ASSISTANT, "\n\n" + budget))  # 发预算
    #   逐日结构也一起返回：调用方按它拼行程清单（清单只按结构拼），也要写进状态机
    sync = {"sel": sel, "breakdown": breakdown, "itinerary_body": days}
    return f"{sel['summary']}\n\n{body}\n\n{budget}", days, sync  # 交回全文、行程和回写用的数据


def _confirmed_texts(req: ExpressRequirement, sel: dict) -> dict:  # 拼和卡片提交一样的文字，回写状态机要用
    """快速通道选好的交通、酒店，写成和状态机卡片提交后一样的三样：leg_selections、selected_transport_legs、selected_hotels

    回到状态机以后这三样都有人读：行程步、预算步提示词里的"已确认的班次/住宿"，改行程后重新拼正文时的
    "已确认的交通与住宿"，末日返程按哪一班、放哪个时段（itinerary_tools._return_leg）。以前只同步了票价、房价，
    快速通道出完行程后用户说"第二天加个景点"，新正文里交通、住宿就没了，返程也被补到晚上。
    文字格式和 train_flow / flight_flow 的 _fmt_option、hotel_flow 的住宿文字一致；没查到的段只写进展示，不写进 leg_selections
    """
    from app.capabilities.hotel_multi_segment.hotel_flow import _stay_windows  # 放函数里 import
    selections: dict[str, str] = {}  # 每段选了什么
    legs: list[str] = []  # 每段的文字
    for kind, src, dst, pk in sel.get("leg_results") or []:  # 每一段
        key = f"{src}→{dst}"  # 段名
        if kind == "ok" and pk["type"] == "train":  # 高铁
            # 车次、时刻、座位、票价
            selections[key] = f"{pk['no']} {pk['dep']}-{pk['arr']} {pk.get('seat') or ''}{pk['price']:g}元"
        elif kind == "ok":  # 航班
            price = f" {pk['price']:g}元" if pk.get("price") else ""  # 有价才写价
            # 航班号、时刻、价格
            selections[key] = f"{pk.get('flight_no') or '航班'} {pk.get('dep', '')}-{pk.get('arr', '')}{price}"
        # 写一行，没查到也要写清楚
        legs.append(f"{key} {selections.get(key) or ('自驾（快速通道未查询路线）' if _drive_only(req) else '实时班次暂不可用（可现场购票/改期）')}")
    windows = {c: (cin, cout) for c, cin, cout in _stay_windows({  # 算每站的入住退房日期
        # 需求
        "user_requirement": {"departure_city": req.departure_city, "departure_date": req.departure_date,
                             "travel_days": req.travel_days},  # 天数
        "selected_destination": req.destination})}  # 目的地
    hotels: list[str] = []  # 每站的文字
    for kind, city, h in sel.get("hotel_results") or []:  # 每座城
        if city not in windows:       # 当天到、当天走的城市没订酒店
            continue  # 跳过
        head = f"{city}（{windows[city][0]} 至 {windows[city][1]}）"  # 开头：城市和日期
        hotels.append(f"{head}：{h['name']}，{h['price']:g}元/晚" if kind == "ok" else  # 有酒店写酒店
                      # 否则写品牌
                      f"{head}：{_fallback_hotel_brands(req.accommodation_types)}等（实时报价不可用，到店择优选同档位）")
    # 交回这几份文字
    return {"leg_selections": selections, "selected_transport_legs": legs, "selected_hotels": hotels}


# ============== 第 5 步：把结果写进状态机 ==============
async def sync_express_state(conversation_id: str, req: ExpressRequirement,  # 定义异步函数 sync_express_state：收 conversation_id、req、reply 等 5 个参数，不返回值
                             reply: str, plan_id: str | None,  # 回复、清单 id
                             sync: dict | None = None) -> None:  # 回写用的数据
    """快速通道跑完以后，把结果一次性写进这个会话的状态机

    快速通道没经过状态机，状态里什么都没有。写进去以后，用户再改需求就能直接在状态机里接着聊，不用重新问一遍。
    一定要一次写完：同一个会话连着调好几次 aupdate_state 会报 Ambiguous update。
    要在清单存好以后调，那时候行程数据才是全的
    """
    import uuid as _uuid  # 起别名，防止撞名
    from langchain_core.messages import AIMessage, HumanMessage  # 消息类型
    from app.tools.state_transition import _budget_level  # 预算档位算法
    from app.agents.handoffs.travel_agent import create_travel_agent  # 装配 Agent
    from app.models.base import async_session_maker  # 自己开数据库会话
    from app.services.itinerary_plan_service import get_plan  # 查清单

    itinerary_list: list = []  # 清单内容，默认空
    if plan_id:  # 有清单
        async with async_session_maker() as db:  # 开一个数据库会话
            plan = await get_plan(db, plan_id, _uuid.UUID(conversation_id))  # 查这份清单
        itinerary_list = (plan.plan_data.get("itinerary_list") if plan else None) or []  # 取每天的内容

    agent = await create_travel_agent()  # 装配 Agent
    # 一轮里工具会来回调很多次，LangGraph 默认的 25 步上限不够用
    config = {"configurable": {"thread_id": conversation_id}, "recursion_limit": 60}
    requirement = {  # 拼成状态机要的需求
        "departure_city": req.departure_city,  # 出发城市
        "destination": req.destination,  # 目的地
        "departure_date": req.departure_date,  # 出发日期
        "travel_days": req.travel_days,  # 天数
        "adult_count": req.adult_count,  # 成人数
        "children_count": req.children_count,  # 儿童数
        "budget_min": float(req.budget_min or 0),  # 预算下限
        "budget_max": float(req.budget_max or 0),  # 预算上限
        # 预算档位和状态机记需求用同一个函数。以前快速通道没有下限，把上限同时当下限写进去、再按上限分档：
        #   3000-8000 的表单在这里成了 8000-8000、高端型，状态机那边是 3000-8000、舒适型
        "budget_level": _budget_level(req.budget_min, req.budget_max),
        "travel_styles": req.travel_styles,  # 旅行风格
        "special_needs": "",  # 特殊需求
        # 回到状态机后重新查交通、住宿要用（改天数、回退都会重新查）。以前没写，住宿档位就按默认的经济型查
        "transport_types": list(req.transport_types or []),
        "food_preferences": list(req.food_preferences or []),  # 饮食偏好
        "accommodation_types": list(req.accommodation_types or []),  # 住宿类型
    }  # 字典写完了
    # 和 _select_choices 一样：按勾选顺序取第一个认得的交通方式
    # 一个认得的都没勾时写 None，别替用户填 "driving"：回到状态机后会据此走自驾卡片，
    # 等于凭空认定用户要自驾（switch_transport_mode 清空交通方式时也是写 None）
    transport = next((m for m in req.transport_types if m in {"train", "flight", "driving"}), None)
    updates = {  # 要写进状态的内容
        "messages": [  # 消息列表
            HumanMessage(content=(  # 把需求补成一句用户消息
                f"[{'自动确认表单' if req.auto_confirm else '多目的地行程'}] "  # 来源
                f"目的地 {req.destination}，{req.departure_date} 出发，"  # 目的地和日期
                f"{req.travel_days} 天，{req.adult_count + req.children_count} 人，"  # 天数和人数
                f"人均预算≤{req.budget_max or '不限'}元"  # 预算
            )),  # 消息写完了
            AIMessage(content=reply[:2000]),  # 只存摘要，免得 checkpoint 越存越大
        ],  # 消息列表写完了
        "user_id": "",  # 用户 id
        "auto_confirm": True,  # 自动确认
        "user_requirement": requirement,  # 需求
        "selected_destination": req.destination,  # 目的地
        "selected_transport": transport,  # 交通方式
        "selected_accommodation_types": req.accommodation_types or ["economy_hotel"],  # 住宿类型，没填给默认值
        "selected_food_types": req.food_preferences or ["local", "specialty"],  # 餐饮类型，没填给默认值
        "itinerary": itinerary_list,  # 清单内容
        "current_step": "budget_summarization",  # 直接进预算步，用户接着聊才接得上
    }  # 字典写完了
    if sync:  # 有回写数据
        sel = sync.get("sel") or {}  # 取挑选结果
        updates["leg_prices"] = {  # 每段票价
            f"{tr['src']}→{tr['dst']}": float(tr["price"])  # 段名 → 票价
            for tr in (sel.get("transports") or []) if float(tr.get("price") or 0) > 0  # 只要大于 0 的
        }  # 字典写完了
        updates["stay_prices"] = {  # 每城房价
            h["city"]: float(h["price"])  # 城市 → 房价
            for h in (sel.get("hotels") or []) if float(h.get("price") or 0) > 0  # 只要大于 0 的
        }  # 字典写完了
        updates["itinerary_body"] = sync.get("itinerary_body") or []  # 逐日行程结构
        updates.update(_confirmed_texts(req, sel))  # 已选的文字
        if sync.get("breakdown"):  # 有预算明细
            updates["budget"] = sync["breakdown"]  # 写进去
    # 要用异步的 aupdate_state，同步的 update_state 和 AsyncPostgresSaver 一起用会报错
    await agent.aupdate_state(config, updates)
    # 记一条
    app_logger.info("[express] 状态机短期记忆已同步（含 itinerary/预算账本，current_step=budget_summarization）")