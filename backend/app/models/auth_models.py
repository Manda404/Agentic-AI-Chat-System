"""Pydantic authentication schemas for auth_router."""

from typing import Annotated, Literal

from pydantic import AfterValidator, BaseModel, EmailStr, Field

# One account per address, whatever the letter case.
AccountEmail = Annotated[EmailStr, AfterValidator(str.lower)]


class RegisterRequest(BaseModel):
    """Request body for POST /api/v1/auth/register."""
    email: AccountEmail
    password: str = Field(min_length=6)


class LoginRequest(BaseModel):
    """Request body for POST /api/v1/auth/login."""
    email: AccountEmail
    password: str = Field(min_length=6)


class TokenResponse(BaseModel):
    """Successful login response containing a JWT for Authorization: Bearer."""
    access_token: str
    token_type: str = "bearer"
    email: EmailStr


class UserResponse(BaseModel):
    """Minimal authenticated-user representation. The role comes from the stored account, never from the email."""
    email: EmailStr
    role: Literal["user", "admin"] = "user"


