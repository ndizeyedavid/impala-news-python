"""PostgreSQL enum types already present in the Prisma-managed database."""

from __future__ import annotations

from enum import StrEnum

from sqlalchemy.dialects.postgresql import ENUM as PGEnum


class UserRole(StrEnum):
    admin = "admin"
    editor = "editor"
    author = "author"
    intern = "intern"


class ArticleStatus(StrEnum):
    draft = "draft"
    pending_review = "pending_review"
    changes_requested = "changes_requested"
    rejected = "rejected"
    published = "published"
    archived = "archived"


class AuctionStatus(StrEnum):
    active = "active"
    ended = "ended"
    cancelled = "cancelled"


def _enum(enum_cls: type[StrEnum], name: str) -> PGEnum:
    return PGEnum(
        enum_cls,
        name=name,
        create_type=False,
        values_callable=lambda cls: [member.value for member in cls],
    )


user_role_enum = _enum(UserRole, "UserRole")
article_status_enum = _enum(ArticleStatus, "ArticleStatus")
auction_status_enum = _enum(AuctionStatus, "AuctionStatus")

__all__ = [
    "ArticleStatus",
    "AuctionStatus",
    "UserRole",
    "article_status_enum",
    "auction_status_enum",
    "user_role_enum",
]
