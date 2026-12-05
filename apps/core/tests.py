"""Smoke tests for core endpoints."""
from django.urls import reverse
from rest_framework import status
from rest_framework.test import APITestCase


class HealthCheckTests(APITestCase):
    """Verify the API health endpoint responds without authentication."""

    def test_health_endpoint_returns_ok(self):
        response = self.client.get(reverse('core:health'))
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data, {'status': 'ok', 'service': 'dvs_server'})
