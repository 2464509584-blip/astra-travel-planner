"""
安全工具（密码加密、JWT）
"""
from datetime import datetime, timedelta  # 算令牌的过期时间
from typing import Optional  # Optional：过期时长可以不传
import bcrypt  # bcrypt：专门给密码做哈希，自带盐
import jwt  # jwt：签发和解析登录令牌
from app.config import settings  # JWT 密钥从配置里拿

def hash_password(password: str) -> str:
    """哈希密码"""
    salt= bcrypt.gensalt()
    return bcrypt.hashpw(password.encode(), salt).decode()


def verify_password(plain_password:str,hashed_password:str) -> bool:
    """验证密码"""
    return bcrypt.checkpw(plain_password.encode(), hashed_password.encode())

SECRET_KEY = settings.jwt_secret_key
ALGORITHM = 'HS256'
ACCESS_TOKEN_EXPIRE_MINUTES = 60*24*7

def create_access_token(data:dict,expires_delta:Optional[datetime]=None) -> str:
    """创建JWT访问令牌"""
    to_encode = data.copy()

    if expires_delta:
        expire = datetime.utcnow() + expires_delta

    else:
        expire= datetime.utcnow() + timedelta(minutes=ACCESS_TOKEN_EXPIRE_MINUTES)

    to_encode.update({"exp":expire})

    encoded_jwt= jwt.encode(to_encode,SECRET_KEY,algorithm=ALGORITHM)
    return encoded_jwt

def decode_access_token(token:str) -> dict:
    """解码JWT令牌"""
    try:
        payload = jwt.decode(token,SECRET_KEY,algorithms=[ALGORITHM])
        return payload
    except jwt.ExpiredSignatureError:
        return None
    except jwt.InvalidTokenError:
        return None