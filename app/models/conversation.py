"""
会话模型
"""
import uuid  # uuid：主键在 Python 里生成
from datetime import datetime  # 时间列的类型
from sqlalchemy import String, DateTime, JSON, ForeignKey, func  # 列类型、外键、取数据库当前时间
from sqlalchemy.orm import Mapped, mapped_column, relationship, foreign  # 声明列和表之间关联的工具
from sqlalchemy.dialects.postgresql import UUID  # PostgreSQL 的 UUID 类型
from app.models.base import Base  # 所有表模型的基类


class Conversation(Base):
    """会话表"""
    id:Mapped[uuid.UUID]=mapped_column(UUID(as_uuid=True),primary_key=True,default=uuid.uuid4)

    user_id:Mapped[uuid.UUID]=mapped_column(UUID(as_uuid=True),ForeignKey("users.id",ondelete="CASCADE"),index=True,)

    title:Mapped[str]=mapped_column(String(200),default="新对话")

    status:Mapped[str]=mapped_column(String(20),default="active",index=True)

    extra_info:Mapped[dict]=mapped_column(JSON,default=dict)

    created_at:Mapped[datetime]=mapped_column(DateTime(timezone=True),default=func.now())

    updated_at:Mapped[datetime]=mapped_column(DateTime(timezone=True),default=func.now())

    user:Mapped["User"]=relationship(back_populates="conversations")
    messages:Mapped[list["Message"]] =relationship(
        back_populates="conversation",
        cascade="all,delete-orphan",
        order_by="Message.created_at",
)
