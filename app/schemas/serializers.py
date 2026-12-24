"""ORM -> camelCase dict serializers matching Prisma response shapes."""

from __future__ import annotations

from typing import Any

from app.core.jsutil import prisma_iso
from app.models.communications import (
    ContactMessage,
    EmailBroadcast,
    EmailJob,
    Feedback,
    NewsletterSubscriber,
    Popup,
)
from app.models.content import Article, Category, Comment, User
from app.models.promotions import Ad, Advertisement, Auction, Bid, Media

_UNSET: Any = object()


def serialize_category(category: Category) -> dict[str, Any]:
    return {
        "id": category.id,
        "name": category.name,
        "nameRw": category.name_rw,
        "slug": category.slug,
        "description": category.description,
        "createdAt": prisma_iso(category.created_at),
        "updatedAt": prisma_iso(category.updated_at),
    }


def serialize_category_brief(category: Category) -> dict[str, Any]:
    return {
        "id": category.id,
        "name": category.name,
        "nameRw": category.name_rw,
        "slug": category.slug,
    }


def serialize_user_login(user: User) -> dict[str, Any]:
    return {"id": user.id, "email": user.email, "name": user.name, "role": _str(user.role)}


def serialize_user_me(user: User) -> dict[str, Any]:
    return {
        "id": user.id,
        "email": user.email,
        "name": user.name,
        "role": _str(user.role),
        "createdAt": prisma_iso(user.created_at),
    }


def _str(value: Any) -> Any:
    return str(value) if value is not None else None


def serialize_article(
    article: Article,
    *,
    category: Any = _UNSET,
    comments: Any = _UNSET,
    comments_count: Any = _UNSET,
) -> dict[str, Any]:
    data: dict[str, Any] = {
        "id": article.id,
        "title": article.title,
        "slug": article.slug,
        "content": article.content,
        "excerpt": article.excerpt,
        "imageUrl": article.image_url,
        "youtubeUrl": article.youtube_url,
        "audioUrl": article.audio_url,
        "listenCount": article.listen_count,
        "authorName": article.author_name,
        "categoryId": article.category_id,
        "isBreaking": article.is_breaking,
        "isFeatured": article.is_featured,
        "status": _str(article.status),
        "views": article.views,
        "readTime": article.read_time,
        "tags": article.tags,
        "publishedAt": prisma_iso(article.published_at),
        "createdAt": prisma_iso(article.created_at),
        "updatedAt": prisma_iso(article.updated_at),
    }
    if category is not _UNSET:
        data["category"] = serialize_category_brief(category) if category is not None else None
    if comments is not _UNSET:
        data["comments"] = [serialize_comment_public(c) for c in comments]
    if comments_count is not _UNSET:
        data["_count"] = {"comments": comments_count}
    return data


def serialize_comment_public(comment: Comment) -> dict[str, Any]:
    # Privacy fix: contact details (authorEmail) are never returned publicly.
    return {
        "id": comment.id,
        "content": comment.content,
        "authorName": comment.author_name,
        "articleId": comment.article_id,
        "isApproved": comment.is_approved,
        "createdAt": prisma_iso(comment.created_at),
        "updatedAt": prisma_iso(comment.updated_at),
    }


def serialize_comment_nested(comment: Comment) -> dict[str, Any]:
    return {
        "id": comment.id,
        "content": comment.content,
        "authorName": comment.author_name,
        "createdAt": prisma_iso(comment.created_at),
        "isApproved": comment.is_approved,
    }


def serialize_comment_created(comment: Comment) -> dict[str, Any]:
    return {
        "id": comment.id,
        "content": comment.content,
        "authorName": comment.author_name,
        "createdAt": prisma_iso(comment.created_at),
        "isApproved": comment.is_approved,
    }


def serialize_comment_admin(
    comment: Comment, article: Article | None = None, *, include_article: bool = True
) -> dict[str, Any]:
    data: dict[str, Any] = {
        "id": comment.id,
        "content": comment.content,
        "authorName": comment.author_name,
        "authorEmail": comment.author_email,
        "isApproved": comment.is_approved,
        "createdAt": prisma_iso(comment.created_at),
        "articleId": comment.article_id,
    }
    if include_article:
        data["article"] = (
            {
                "id": article.id,
                "title": article.title,
                "slug": article.slug,
                "authorName": article.author_name,
            }
            if article is not None
            else None
        )
    return data


def serialize_creator(user: User | None, *, include_email: bool) -> dict[str, Any] | None:
    if user is None:
        return None
    data: dict[str, Any] = {"id": user.id, "name": user.name}
    if include_email:
        data["email"] = user.email
    return data


def serialize_seller(user: User | None) -> dict[str, Any] | None:
    if user is None:
        return None
    return {"id": user.id, "name": user.name}


def serialize_ad(ad: Ad, *, creator: Any = _UNSET, include_creator_email: bool = False) -> dict[str, Any]:
    data: dict[str, Any] = {
        "id": ad.id,
        "title": ad.title,
        "description": ad.description,
        "imageUrl": ad.image_url,
        "mobileImageUrl": ad.mobile_image_url,
        "linkUrl": ad.link_url,
        "position": ad.position,
        "placement": ad.placement,
        "startsAt": prisma_iso(ad.starts_at),
        "expiresAt": prisma_iso(ad.expires_at),
        "isActive": ad.is_active,
        "clicks": ad.clicks,
        "impressions": ad.impressions,
        "createdBy": ad.created_by,
        "createdAt": prisma_iso(ad.created_at),
        "updatedAt": prisma_iso(ad.updated_at),
    }
    if creator is not _UNSET:
        data["creator"] = serialize_creator(creator, include_email=include_creator_email)
    return data


def serialize_advertisement(ad: Advertisement) -> dict[str, Any]:
    return {
        "id": ad.id,
        "title": ad.title,
        "fullDescription": ad.full_description,
        "company": ad.company,
        "category": ad.category,
        "imageUrl": ad.image_url,
        "location": ad.location,
        "deadline": prisma_iso(ad.deadline),
        "views": ad.views,
        "applicants": ad.applicants,
        "contactPhone": ad.contact_phone,
        "contactEmail": ad.contact_email,
        "contactWebsite": ad.contact_website,
        "contactAddress": ad.contact_address,
        "requirements": ad.requirements,
        "benefits": ad.benefits,
        "isActive": ad.is_active,
        "isFeatured": ad.is_featured,
        "placement": ad.placement,
        "expiresAt": prisma_iso(ad.expires_at),
        "createdAt": prisma_iso(ad.created_at),
        "updatedAt": prisma_iso(ad.updated_at),
    }


def serialize_bid(bid: Bid, *, user: Any = _UNSET) -> dict[str, Any]:
    data: dict[str, Any] = {
        "id": bid.id,
        "auctionId": bid.auction_id,
        "userId": bid.user_id,
        "amount": bid.amount,
        "bidTime": prisma_iso(bid.bid_time),
    }
    if user is not _UNSET:
        data["user"] = user
    return data


def serialize_auction(
    auction: Auction,
    *,
    seller: Any = _UNSET,
    bids: Any = _UNSET,
) -> dict[str, Any]:
    data: dict[str, Any] = {
        "id": auction.id,
        "title": auction.title,
        "fullDescription": auction.full_description,
        "currentBid": auction.current_bid,
        "startingBid": auction.starting_bid,
        "minIncrement": auction.min_increment,
        "endTime": prisma_iso(auction.end_time),
        "status": _str(auction.status),
        "images": auction.images,
        "category": auction.category,
        "condition": auction.condition,
        "location": auction.location,
        "shipping": auction.shipping,
        "returns": auction.returns,
        "sellerId": auction.seller_id,
        "totalBids": auction.total_bids,
        "watchers": auction.watchers,
        "isFeatured": auction.is_featured,
        "createdAt": prisma_iso(auction.created_at),
        "updatedAt": prisma_iso(auction.updated_at),
    }
    if seller is not _UNSET:
        data["seller"] = serialize_seller(seller)
    if bids is not _UNSET:
        data["bids"] = bids
    return data


def serialize_subscriber(sub: NewsletterSubscriber) -> dict[str, Any]:
    return {
        "id": sub.id,
        "email": sub.email,
        "name": sub.name,
        "isActive": sub.is_active,
        "subscribedAt": prisma_iso(sub.subscribed_at),
    }


def serialize_broadcast(broadcast: EmailBroadcast) -> dict[str, Any]:
    return {
        "id": broadcast.id,
        "subject": broadcast.subject,
        "type": broadcast.type,
        "audience": broadcast.audience,
        "recipientCount": broadcast.recipient_count,
        "status": broadcast.status,
        "createdAt": prisma_iso(broadcast.created_at),
    }


def serialize_media(media: Media) -> dict[str, Any]:
    return {
        "id": media.id,
        "url": media.url,
        "publicId": media.public_id,
        "fileName": media.file_name,
        "mimeType": media.mime_type,
        "size": media.size,
        "width": media.width,
        "height": media.height,
        "altText": media.alt_text,
        "usageCount": media.usage_count,
        "createdAt": prisma_iso(media.created_at),
        "updatedAt": prisma_iso(media.updated_at),
    }


def serialize_feedback(item: Feedback) -> dict[str, Any]:
    return {
        "id": item.id,
        "rating": item.rating,
        "kind": item.kind,
        "message": item.message,
        "liked": item.liked,
        "page": item.page,
        "device": item.device,
        "language": item.language,
        "isRead": item.is_read,
        "createdAt": prisma_iso(item.created_at),
    }


def serialize_contact(item: ContactMessage) -> dict[str, Any]:
    return {
        "id": item.id,
        "name": item.name,
        "email": item.email,
        "subject": item.subject,
        "message": item.message,
        "isRead": item.is_read,
        "createdAt": prisma_iso(item.created_at),
    }


def serialize_popup(popup: Popup) -> dict[str, Any]:
    return {
        "id": popup.id,
        "title": popup.title,
        "body": popup.body,
        "imageUrl": popup.image_url,
        "ctaLabel": popup.cta_label,
        "ctaUrl": popup.cta_url,
        "ctaAction": popup.cta_action,
        "format": popup.format,
        "pageTarget": popup.page_target,
        "categorySlug": popup.category_slug,
        "triggerType": popup.trigger_type,
        "triggerValue": popup.trigger_value,
        "frequency": popup.frequency,
        "priority": popup.priority,
        "startsAt": prisma_iso(popup.starts_at),
        "endsAt": prisma_iso(popup.ends_at),
        "isActive": popup.is_active,
        "impressions": popup.impressions,
        "clicks": popup.clicks,
        "dismissals": popup.dismissals,
        "createdAt": prisma_iso(popup.created_at),
        "updatedAt": prisma_iso(popup.updated_at),
    }


def serialize_email_job(job: EmailJob) -> dict[str, Any]:
    return {
        "id": job.id,
        "kind": job.kind,
        "status": job.status,
        "subject": job.subject,
        "type": job.type,
        "audience": job.audience,
        "total": job.total,
        "sent": job.sent,
        "failed": job.failed,
        "articleCount": job.article_count,
        "error": job.error,
        "createdAt": prisma_iso(job.created_at),
        "updatedAt": prisma_iso(job.updated_at),
    }


__all__ = [
    "serialize_ad",
    "serialize_advertisement",
    "serialize_article",
    "serialize_auction",
    "serialize_bid",
    "serialize_broadcast",
    "serialize_category",
    "serialize_category_brief",
    "serialize_comment_admin",
    "serialize_comment_created",
    "serialize_comment_nested",
    "serialize_comment_public",
    "serialize_contact",
    "serialize_creator",
    "serialize_email_job",
    "serialize_feedback",
    "serialize_media",
    "serialize_popup",
    "serialize_seller",
    "serialize_subscriber",
    "serialize_user_login",
    "serialize_user_me",
]
