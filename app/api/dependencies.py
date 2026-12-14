"""
API 依赖项
"""
from fastapi import Depends, HTTPException, status  # Depends 依赖注入；HTTPException 抛错；status 状态码常量
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials  # 从请求头取 Bearer 令牌
from sqlalchemy.ext.asyncio import AsyncSession  # 数据库会话的类型
from sqlalchemy import select  # select 拼查询语句
from app.models.base import get_db  # 一个请求借一个数据库会话
from app.models.user import User  # 用户表
from app.utils.security import decode_access_token  # 解令牌的函数

security = HTTPBearer()


async def get_current_user(
        credentials: HTTPAuthorizationCredentials = Depends(security),
        db: AsyncSession = Depends(get_db)
):
    """获取当前登录用户"""
    token = credentials.credentials

    payload=decode_access_token(token)

    if payload is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED,
                            detail="令牌无效或已过期")
    user_id = payload.get("sub")

    if user_id is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND,
                            detail="令牌格式错误")

    result = await db.execute(select(User).where(User.id == user_id))
    user = result.scalar_one_or_none()
    if user is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND,
                            detail = "用户不存在")

    return user
