"""
用户相关的 Pydantic 模型
"""
from pydantic import BaseModel, EmailStr, Field  # BaseModel 定结构；EmailStr 校验邮箱；Field 配规则
from typing import Optional, Dict, Any  # 类型提示
from datetime import datetime  # 时间字段的类型
import uuid  # id 字段的类型

class UserRegister(BaseModel):
    """用户注册"""
    username:str =Field(...,min_length=1,max_length=50)
    email: EmailStr
    password:str =Field(...,min_length=6)

class UserLogin(BaseModel):
    """用户登录"""
    username:str
    password:str

class UserResponse(BaseModel):
    """用户信息响应"""
    id:uuid.UUID
    username:str
    email:str
    preferences:Optional[Dict[str,Any]]
    created_at:datetime


    class Config:
        from_attributes = True
class TokenResponse(BaseModel):
    """令牌响应"""
    access_token:str
    token_type:str="bearer"
    user:UserResponse
