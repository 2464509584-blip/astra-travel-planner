"""
会话相关的 Pydantic 模型
"""
from pydantic import BaseModel  # BaseModel 定结构
from typing import Optional  # Optional：可以不传
from datetime import datetime  # 时间字段的类型
import uuid  # id 字段的类型

class ConversationCreate(BaseModel):
    """创建会话"""
    title:Optional[str] ="新对话"


class ConversationUpdate(BaseModel):
    """更新会话"""
    title:Optional[str]=None
    status:Optional[str]=None

class ConversationResponse(BaseModel):
    """会话响应"""
    id: uuid.UUID
    user_id:uuid.UUID
    title:str
    status:str
    extra_info:dict
    created_at:datetime
    updated_at:datetime

    class Config:
        from_attributes = True

        