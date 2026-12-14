"""
SQLAlchemy 基础配置
"""
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine, async_sessionmaker  # 异步会话、异步引擎、会话工厂
from sqlalchemy.orm import DeclarativeBase, declared_attr  # ORM 基类，以及按类动态生成属性的工具
from app.config import settings


class Base(DeclarativeBase):
    """基础模型类"""

    @declared_attr
    def __tablename__(cls) -> str:
        """自动生成表名(类名转小写)"""
        return cls.__name__.lower()

    def to_list(self):
        """转换为字典"""
        return {c.name:getattr(self, c.name) for c in self.__table__.columns}


engine = create_async_engine(settings.database_url.replace("postgresql://","postgresql+asyncpg://"),
                             echo = settings.debug,
                             pool_size = 10,
                             max_overflow =20)

async_session_maker = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)

async def get_db():
    """获取数据库会话（依赖注入）"""
    async with async_session_maker() as session:
        try:
            yield session
            await session.commit()

        except Exception:
            await session.rollback()
            raise
        finally:
            await session.close()

async def init_db():
    """初始化数据库表"""
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
