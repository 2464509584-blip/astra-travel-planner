"""
用户模型
"""
import uuid  # uuid：主键在 Python 里生成
from typing import Optional  # Optional：可以为空的列
from datetime import datetime  # 时间列的类型
from sqlalchemy import String, DateTime, JSON, func  # 列类型，以及 func.now 取数据库当前时间
from sqlalchemy.orm import Mapped, mapped_column, relationship  # 声明列和表之间关联的工具
from sqlalchemy.dialects.postgresql import UUID  # PostgreSQL 的 UUID 类型
from app.models.base import Base  # 所有表模型的基类


class User(Base):
    """用户表"""
    __tablename__ = "users"
    id:Mapped[uuid.UUID]= mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4
    )

    username:Mapped[Optional[str]] = mapped_column(String(50),unique=True,index=True,nullable=True)
    email:Mapped[Optional[str]] = mapped_column(String(100),unique=True,index=True,nullable=True)
    password_hash:Mapped[Optional[str]] = mapped_column(String(255),index=True,nullable=True)

    preferences:Mapped[dict]= mapped_column(JSON,default=dict,nullable=True)

    created_at:Mapped[datetime]= mapped_column(DateTime,default =func.now())
    updated_at:Mapped[datetime]= mapped_column(DateTime,default=func.now(),onupdate=func.now())

    conversations:Mapped[list["Conversation"]] = relationship(
        back_populates="user",
        cascade="all,delete-orphan"
    )
