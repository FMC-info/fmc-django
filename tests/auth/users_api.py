"""Management of the users mounted as a project does it: a viewset and a serializer on the bases of the package."""

from django.contrib.auth import get_user_model
from rest_framework.routers import SimpleRouter

from fmc_django.auth.users import UserManageSerializerBase, UserManageViewSetBase

User = get_user_model()


class UserSerializer(UserManageSerializerBase):
    class Meta(UserManageSerializerBase.Meta):
        model = User
        # Con l'accesso per email il campo di accesso è l'email stessa.
        fields = [
            "id",
            *dict.fromkeys([User.USERNAME_FIELD, "email"]),
            "is_active",
            "is_staff",
            "is_superuser",
            "last_login",
        ]


class UserViewSet(UserManageViewSetBase):
    queryset = User.objects.all()
    serializer_class = UserSerializer


router = SimpleRouter()
router.register("users", UserViewSet, basename="manage-user")
