"""
用户管理 API
"""
from fastapi import APIRouter, Depends, HTTPException, status  # 路由、依赖注入、抛错、状态码常量
from sqlalchemy.ext.asyncio import AsyncSession  # 数据库会话的类型
from sqlalchemy import select  # select 拼查询语句
from app.models.base import get_db  # 一个请求借一个数据库会话
from app.models.user import User  # 用户表
from app.schemas.user import UserRegister, UserLogin, UserResponse, TokenResponse  # 入参和出参的结构
from app.utils.security import hash_password, verify_password, create_access_token  # 密码哈希、校验密码、签令牌
from app.api.dependencies import get_current_user  # 鉴权依赖

router = APIRouter(prefix="/users",tags=["用户管理"])

@router.post("/register",response_model=TokenResponse)
async def register(
        user_data:UserRegister,
        db:AsyncSession = Depends(get_db),
):
    """用户注册"""
    result = await db.execute(select(User).where(User.username==user_data.username))
    if result.scalar_one_or_none():
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST,
                            detail="用户名已注册")

    result = await db.execute(select(User).where(User.email==user_data.email))
    if result.scalar_one_or_none():
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST,
                            detail= "邮箱已被注册")

    user = User(
        username=user_data.username,
        email=user_data.email,
        password_hash = hash_password(user_data.password),
        preferences={}
    )

    db.add(user)
    await db.commit()
    await db.refresh(user)

    access_token = create_access_token(data={"sub":str(user.id)})

    return TokenResponse(access_token=access_token,
                         user=UserResponse.from_orm(user))

@router.post("/login",response_model=TokenResponse)
async def login(
        credentials:UserLogin,
        db:AsyncSession = Depends(get_db),
):
    """用户登录"""
    result = await db.execute(select(User).where(User.username==credentials.username))
    user = result.scalar_one_or_none()

    if not user or not user.password_hash or not verify_password(
            credentials.password, user.password_hash
    ):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED,
                            detail="用户名或者密码错误")

    access_token = create_access_token(data={"sub":str(user.id)})


    return TokenResponse(access_token=access_token,
                         user=UserResponse.from_orm(user))


@router.get("/me", response_model=UserResponse)
async def get_current_user_info(
    user: User = Depends(get_current_user),
) -> UserResponse:
    """获取当前用户信息。"""
    return UserResponse.model_validate(user)