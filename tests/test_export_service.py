"""
Unit tests for export service
"""

import pytest
import json
import tempfile
from pathlib import Path
from unittest.mock import Mock, patch
from webapp.export_service import ExportService


class TestExportService:
    """Test cases for ExportService"""

    @pytest.fixture
    def export_service(self):
        """Create export service instance"""
        return ExportService()

    @pytest.fixture
    def mock_credentials(self):
        """Mock Rocket.Chat credentials"""
        return {
            "base_url": "https://test.rocket.chat",
            "user_id": "test_user_id",
            "auth_token": "test_auth_token"
        }

    def test_list_rooms_validation(self, export_service):
        """Test room listing with validation"""
        # Test missing credentials
        with pytest.raises(ValueError, match="Rocket.Chat URL is not specified"):
            export_service.list_rooms({})

        # Test invalid URL
        with pytest.raises(ValueError, match="User ID is not specified"):
            export_service.list_rooms({"base_url": "https://test.com"})

    @patch('webapp.export_service.exporter.get_subscriptions')
    def test_list_rooms_success(self, mock_get_subs, export_service, mock_credentials):
        """Test successful room listing"""
        mock_get_subs.return_value = [
            {"_id": "room1", "name": "General", "t": "c"},
            {"_id": "room2", "name": "Private", "t": "p"}
        ]

        with patch('webapp.export_service.exporter.configure_tokens'):
            result = export_service.list_rooms(mock_credentials)

        assert len(result) == 2
        assert result[0]["id"] == "room1"
        assert result[0]["name"] == "General"
        assert result[0]["type"] == "Public Channel"

    def test_start_job_validation(self, export_service, mock_credentials):
        """Test job start validation"""
        # Test empty room_ids
        with pytest.raises(ValueError, match="No rooms selected for export"):
            export_service.start_job(mock_credentials, [])

    @patch('webapp.export_service.exporter.configure_tokens')
    @patch('webapp.export_service.exporter.get_subscriptions')
    def test_start_job_success(self, mock_get_subs, mock_configure, export_service, mock_credentials):
        """Test successful job start"""
        mock_get_subs.return_value = [{"_id": "room1", "rid": "room1"}]

        job = export_service.start_job(mock_credentials, ["room1"])

        assert "id" in job
        assert job["status"] == "queued"
        assert "started_at" in job

    def test_get_job(self, export_service, mock_credentials):
        """Test job retrieval"""
        # Start a job
        job = export_service.start_job(mock_credentials, ["room1"])
        job_id = job["id"]

        # Retrieve it
        retrieved = export_service.get_job(job_id)
        assert retrieved is not None
        assert retrieved["id"] == job_id

        # Test non-existent job
        assert export_service.get_job("nonexistent") is None

    def test_cancel_job(self, export_service, mock_credentials):
        """Test job cancellation"""
        # Start a job
        job = export_service.start_job(mock_credentials, ["room1"])
        job_id = job["id"]

        # Cancel it
        assert export_service.cancel_job(job_id) is True

        # Check status
        job_data = export_service.get_job(job_id)
        assert job_data["status"] == "cancelled"
        assert "cancelled_at" in job_data

        # Test cancelling non-existent job
        assert export_service.cancel_job("nonexistent") is False

    def test_get_export_stats_empty(self, export_service):
        """Test stats when no exports exist"""
        with patch('webapp.export_service.exporter.EXPORTS_CHATS_DIR', Path("/nonexistent")):
            stats = export_service.get_export_stats()

        assert stats["total_exports"] == 0
        assert stats["total_messages"] == 0
        assert stats["total_files"] == 0

    def test_skip_current_room_no_job(self, export_service):
        """Test skipping room for non-existent job"""
        assert export_service.skip_current_room("nonexistent") is False

    def test_delete_export_path_traversal(self, export_service):
        """Test that path traversal is rejected"""
        assert export_service.delete_export("../etc/passwd") is False
        assert export_service.delete_export("export_test/../../etc") is False
        assert export_service.delete_export("not_export_prefix") is False


if __name__ == "__main__":
    pytest.main([__file__])
