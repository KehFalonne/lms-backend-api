from django.shortcuts import get_object_or_404
from rest_framework import status
from rest_framework.views import APIView

from apps.accounts.permissions import IsAuthenticatedAndActive
from apps.common.responses import error_response, success_response
from apps.discussions.api.access import can_moderate, can_participate
from apps.discussions.models import DiscussionForum, DiscussionTopic
from apps.discussions.serializers import (
    DiscussionTopicDetailSerializer,
    DiscussionTopicSerializer,
)
from apps.common.feature_flags import FeatureEnabled


class ForumTopicListCreateView(APIView):
    """GET/POST /api/v1/forums/{forum_id}/topics/"""

    serializer_class = DiscussionTopicSerializer
    permission_classes = [IsAuthenticatedAndActive, FeatureEnabled("feature.discussions")]

    def _forum(self, forum_id):
        return get_object_or_404(DiscussionForum, pk=forum_id)

    def get(self, request, forum_id):
        forum = self._forum(forum_id)
        if not can_participate(request.user, forum.course_offering):
            return error_response(
                "You are not enrolled in this course.", status_code=403
            )
        qs = forum.topics.filter(deleted_at__isnull=True)
        return success_response(data=DiscussionTopicSerializer(qs, many=True).data)

    def post(self, request, forum_id):
        forum = self._forum(forum_id)
        if not can_participate(request.user, forum.course_offering):
            return error_response(
                "You are not enrolled in this course.", status_code=403
            )
        if forum.is_locked and not can_moderate(request.user, forum.course_offering):
            return error_response("This forum is locked.", status_code=400)
        serializer = DiscussionTopicSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        serializer.validated_data.pop("forum_id", None)
        topic = DiscussionTopic.objects.create(
            forum=forum,
            created_by=request.user,
            **serializer.validated_data,
        )
        return success_response(
            data=DiscussionTopicSerializer(topic).data,
            message="Topic created.",
            status=status.HTTP_201_CREATED,
        )


class TopicDetailView(APIView):
    """GET/PATCH/DELETE /api/v1/topics/{id}/"""

    serializer_class = DiscussionTopicDetailSerializer
    permission_classes = [IsAuthenticatedAndActive, FeatureEnabled("feature.discussions")]

    def _get(self, pk):
        return get_object_or_404(DiscussionTopic, pk=pk, deleted_at__isnull=True)

    def get(self, request, pk):
        topic = self._get(pk)
        if not can_participate(request.user, topic.forum.course_offering):
            return error_response(
                "You are not enrolled in this course.", status_code=403
            )
        return success_response(data=DiscussionTopicDetailSerializer(topic).data)

    def _can_act(self, request, topic):
        return topic.created_by_id == request.user.id or can_moderate(
            request.user, topic.forum.course_offering
        )

    def patch(self, request, pk):
        topic = self._get(pk)
        if not self._can_act(request, topic):
            return error_response("Not allowed.", status_code=403)

        is_moderator = can_moderate(request.user, topic.forum.course_offering)
        # Authors can only edit title/body; moderators can also pin/lock.
        allowed_fields = {"title", "body", "is_pinned", "is_locked"}
        if not is_moderator:
            allowed_fields = {"title", "body"}

        payload = {k: v for k, v in request.data.items() if k in allowed_fields}
        serializer = DiscussionTopicSerializer(topic, data=payload, partial=True)
        serializer.is_valid(raise_exception=True)
        serializer.save(is_edited=True)
        return success_response(data=DiscussionTopicSerializer(topic).data)

    def delete(self, request, pk):
        topic = self._get(pk)
        if not self._can_act(request, topic):
            return error_response("Not allowed.", status_code=403)
        from django.utils import timezone

        topic.deleted_at = timezone.now()
        topic.save(update_fields=["deleted_at", "updated_at"])
        return success_response(message="Topic deleted.")
