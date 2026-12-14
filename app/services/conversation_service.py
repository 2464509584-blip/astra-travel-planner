"""会话相关的业务逻辑：/api/v1/conversations 接口和对话服务都用这里，只有这一份实现"""
import uuid  # uuid：把字符串转成 UUID
from uuid import UUID  # UUID 类型，给类型提示用
from sqlalchemy.ext.asyncio import AsyncSession  # 数据库会话的类型
from sqlalchemy import select  # select 拼查询语句

from app.models.conversation import Conversation  # 会话表

async def create_conversation(db: AsyncSession, user_id:UUID,title:str="新对话") -> Conversation:
    """新建一个会话，存进数据库"""
    conv = Conversation(user_id=user_id, title=title,status = "active")
    db.add(conv)
    await db.commit()
    await db.refresh(conv)
    return conv

async def list_conversations(db: AsyncSession, user_id:UUID) -> list[Conversation]:
    """这个是用户的会话列表：去掉软删除的，按更新时间从新到旧"""
    result = await db.execute(
        select(Conversation)
        .where(Conversation.user_id == user_id)
        .where(Conversation.status != "deleted")
        .order_by(Conversation.updated_at.desc())
    )

    return list(result.scalars().all())


async def get_owned_conversation(db: AsyncSession, session_id:str,user_id:UUID) -> Conversation:
    """按前端传的会话id(字符串)查这个用户的会话id；id格式不对或者不存在都返回None"""
    try:
        conv_id = uuid.UUID(session_id)
    except ValueError:
        return None
    result = await db.execute(
        select(Conversation)
        .where(Conversation.id==conv_id,Conversation.user_id==user_id)



    )
    return result.scalar_one_or_none()


