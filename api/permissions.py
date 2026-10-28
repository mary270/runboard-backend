"""Who may do what through the API. The roles themselves are in accounts/roles.py.

DRF asks a permission class twice:
- has_permission(): before the view does anything. "May this user add runs at all?"
- has_object_permission(): once the row is loaded. "May this user change this run?"
"""

from rest_framework.permissions import SAFE_METHODS, BasePermission, DjangoModelPermissions


class RolePermissions(DjangoModelPermissions):
    """The role's model permissions: view_run to read, add_run to POST, and so on.

    DjangoModelPermissions maps each method to a permission of the view's model. Its
    default lets any logged-in user GET; here reading needs view_<model> too, so the
    roles decide reading as well as writing.
    """

    perms_map = {
        **DjangoModelPermissions.perms_map,
        'GET': ['%(app_label)s.view_%(model_name)s'],
        'HEAD': ['%(app_label)s.view_%(model_name)s'],
        'OPTIONS': ['%(app_label)s.view_%(model_name)s'],
    }


class OwnerCanChange(BasePermission):
    """Anyone who can see a run may read it. Only the owner of its project may change it.

    The views only load runs the user can see (visible_to), so reading needs no check here.
    A Reviewer sees everyone's runs, but RolePermissions already refused their writes.
    """

    def has_object_permission(self, request, view, obj):
        if request.method in SAFE_METHODS:
            return True
        return obj.project.owner_id == request.user.id
