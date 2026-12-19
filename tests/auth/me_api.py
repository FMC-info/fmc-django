"""The profile of the logged user as a project mounts it: a view and a serializer with the required-change flag."""

from django.contrib.auth import get_user_model
from rest_framework import serializers
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from fmc_django.auth.serializers import PasswordChangeRequiredField
from fmc_django.common.views import APIView

User = get_user_model()


class MeSerializer(serializers.ModelSerializer):
    password_change_required = PasswordChangeRequiredField()

    class Meta:
        model = User
        # Con l'accesso per email il campo di accesso è l'email stessa: va scritta una volta sola.
        fields = ["id", *dict.fromkeys([User.USERNAME_FIELD, "email"]), "password_change_required"]


class MeView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        return Response(MeSerializer(request.user).data)

    def patch(self, request):
        serializer = MeSerializer(request.user, data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        serializer.save()
        return Response(serializer.data)
