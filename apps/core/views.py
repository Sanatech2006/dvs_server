"""Core API views."""
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView


class HealthCheckView(APIView):
    """Public liveness endpoint for verifying API availability."""

    authentication_classes = []
    permission_classes = [AllowAny]

    def get(self, request):
        """Return basic service health status."""
        return Response({'status': 'ok', 'service': 'dvs_server'})
