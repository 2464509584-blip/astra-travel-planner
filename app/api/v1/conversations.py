"""
会话管理 API
"""
from fastapi import APIRouter, Depends, HTTPException, status  # 路由、依赖注入、抛错、状态码常量
from sqlalchemy.ext.asyncio import AsyncSession  # 数据库会话的类型
from sqlalchemy import select  # select 拼查询语句
from app.models.base import get_db  # 一个请求借一个数据库会话
from app.models.user import User  # 用户表
from app.models.conversation import Conversation  # 会话表
# 入参和出参的结构
from app.schemas.conversation import ConversationCreate, ConversationUpdate, ConversationResponse
from app.services import conversation_service  # 会话相关的逻辑都放在服务层
from app.api.dependencies import get_current_user  # 鉴权依赖

router  =APIRouter(prefix="/conversations",tags=["会话管理"])

@router.post("",response_model=ConversationResponse)
async def create_conversation(
       data: ConversationCreate,
       user: User = Depends(get_current_user),
        db: AsyncSession = Depends(get_db)
):
    """创建新会话"""
    title = data.title if data.title is not None else "新对话"
    conversation = await conversation_service.create_conversation(
        db, user.id, title=title
    )
    return ConversationResponse.from_orm(conversation)

@router.get("",response_model=list[ConversationResponse])
async def list_conversations(
        user:User = Depends(get_current_user),
        db: AsyncSession = Depends(get_db)

):
    """获取用户的所有会话"""
    conversations = await conversation_service.list_conversations(db,user.id)
    return [ConversationResponse.from_orm(c) for c in conversations]



@router.get("/{conversation_id}",response_model=ConversationResponse)
async def get_conversation(
        conversation_id: str,
        user: User = Depends(get_current_user),
        db: AsyncSession = Depends(get_db)

):
    """获取会话详情"""
    result  = await db.execute(
        select(Conversation)
        .where(Conversation.id==conversation_id)
        .where(Conversation.user_id==user.id)
    )
    conversation =  result.scalar_one_or_none()

    if not conversation:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND,
                            detail="会话不存在")

    return ConversationResponse.from_orm(conversation)


@router.patch("/{conversation_id}")
async def update_conversation(
        conversation_id: str,
        data: ConversationUpdate,
        user: User = Depends(get_current_user),
        db: AsyncSession = Depends(get_db)
):
    """更新会话"""
    result  = await db.execute(
        select(Conversation)
        .where(Conversation.id==conversation_id)
        .where(Conversation.user_id==user.id)
    )

    conversation = result.scalar_one_or_none()

    if not conversation:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND,
                            detail="会话不存在")


    if data.title is not None:
        conversation.title = data.title

    if data.status is not None:
        conversation.status = data.status

    await db.commit()
    await db.refresh(conversation)

    return ConversationResponse.from_orm(conversation)


@router.delete("/{conversation_id}")
async def delete_conversation(
        conversation_id: str,
        user: User = Depends(get_current_user),
        db: AsyncSession = Depends(get_db)

):
    """删除会话（软删除）"""
    result  = await db.execute(
        select(Conversation)
        .where(Conversation.id==conversation_id)
        .where(Conversation.user_id==user.id)
    )
    conversation  =result.scalar_one_or_none()

    if not conversation:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND,
                            detail="会话不存在")

    conversation.status = "deleted"

    await db.commit()

    return {"message":"会话已删除"}