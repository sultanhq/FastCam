import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch, MagicMock

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"tools"))
import wifi_mesh

class MeshCliTests(unittest.TestCase):
    def test_scan_authenticated_and_safe(self):
        # Arrange - a representative camera reply.
        response=MagicMock(status=200)
        response.read.return_value=json.dumps({"aps":[{"rssi":-75}]}).encode()
        conn=MagicMock()
        conn.getresponse.return_value=response
        # Act
        with patch.object(wifi_mesh.http.client,"HTTPConnection",return_value=conn):
            data=wifi_mesh.request("camera.local","private-token","scan")
        # Assert
        self.assertEqual(data["aps"][0]["rssi"],-75)
        conn.request.assert_called_once_with("GET","/api/wifi/scan",body=None,headers={"X-FastCam-Token":"private-token","Connection":"close"})
        conn.close.assert_called_once()
    def test_reselect_never_retries_busy_or_rate_limit(self):
        # Arrange
        for status in (409,429):
            response=MagicMock(status=status)
            response.read.return_value=b"busy or rate limited"
            conn=MagicMock()
            conn.getresponse.return_value=response
            # Act / Assert - one POST and a clear rejection.
            with patch.object(wifi_mesh.http.client,"HTTPConnection",return_value=conn), self.assertRaisesRegex(RuntimeError,str(status)):
                wifi_mesh.request("camera.local","private-token","reselect")
            conn.request.assert_called_once_with("POST","/api/wifi/roam",body=b"",headers={"X-FastCam-Token":"private-token","Connection":"close"})
            conn.close.assert_called_once()
if __name__=="__main__":
    unittest.main()
