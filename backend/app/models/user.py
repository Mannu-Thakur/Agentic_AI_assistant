import uuid
from sqlalchemy import Column, String, Boolean, DateTime, ForeignKey, Integer, JSON, Float
from sqlalchemy.orm import relationship
from sqlalchemy.sql import func
from app.core.database import Base

class User(Base):
    __tablename__ = "users"

    id = Column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    email = Column(String(255), unique=True, nullable=False, index=True)
    hashed_password = Column(String(255), nullable=True)  # Nullable for OAuth-only users
    full_name = Column(String(255), nullable=True)
    avatar_url = Column(String(500), nullable=True)
    is_active = Column(Boolean, default=True)
    role = Column(String(50), default="user", nullable=False)
    created_at = Column(DateTime(timezone=True), server_default=func.now())

    # Relationships
    preferences = relationship("UserPreference", back_populates="user", uselist=False, cascade="all, delete-orphan")
    chats = relationship("Chat", back_populates="user", cascade="all, delete-orphan")
    documents = relationship("Document", back_populates="user", cascade="all, delete-orphan")
    memories = relationship("Memory", back_populates="user", cascade="all, delete-orphan")
    api_keys = relationship("ApiKey", back_populates="user", cascade="all, delete-orphan")
    identities = relationship("UserIdentity", back_populates="user", cascade="all, delete-orphan")


class UserPreference(Base):
    __tablename__ = "user_preferences"

    id = Column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    user_id = Column(String(36), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, unique=True)
    default_model = Column(String(100), nullable=True)
    theme = Column(String(20), default="dark")
    system_prompt_override = Column(String(2000), nullable=True)
    developer_mode = Column(Boolean, default=False)
    
    # Generation & UI parameters
    temperature = Column(Float, default=0.7)
    max_tokens = Column(Integer, default=2048)
    streaming = Column(Boolean, default=True)
    font_size = Column(String(20), default="md")
    compact_mode = Column(Boolean, default=False)
    contrast_mode = Column(String(20), default="normal")
    accent_color = Column(String(20), default="blue")
    language = Column(String(20), default="en")
    higher_intelligence = Column(Boolean, default=True)
    enable_dictation = Column(Boolean, default=True)
    improve_model = Column(Boolean, default=True)
    features = Column(JSON, nullable=True)

    updated_at = Column(DateTime(timezone=True), onupdate=func.now(), server_default=func.now())

    # Relationships
    user = relationship("User", back_populates="preferences")


class ApiKey(Base):
    __tablename__ = "api_keys"

    id = Column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    user_id = Column(String(36), ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    provider_name = Column(String(50), nullable=False)  # groq, gemini, openrouter, custom
    encrypted_api_key = Column(String(500), nullable=True)
    status = Column(String(50), default="UNCONFIGURED", nullable=False)
    verified_at = Column(DateTime(timezone=True), nullable=True)
    last_checked = Column(DateTime(timezone=True), nullable=True)
    last_error = Column(String(1000), nullable=True)
    available_models = Column(JSON, nullable=True)
    quota = Column(String(255), nullable=True)
    organization = Column(String(255), nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), onupdate=func.now(), server_default=func.now())

    # Relationships
    user = relationship("User", back_populates="api_keys")
