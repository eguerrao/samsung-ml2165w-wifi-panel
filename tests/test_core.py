import base64
import json
import subprocess
import tempfile
import unittest
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import panel


STATUS_XML = b"""<?xml version="1.0" encoding="UTF-8"?>
<root><PRINTERSETTINGSINFO><INFORMATION string="Connection Status">
<LINK_STATUS current="Connected"/><SSID current="TestNet"/><OPMODE current="Infrastructure"/>
<LINK_QUALITY current="Good"/><CHANNEL current="9"/><HOST_NAME current="SEC000000000000"/>
<IPADDRESS current="192.168.1.50"/><SUBNET current="255.255.255.0"/><GATEWAY current="192.168.1.1"/>
<IPSETTINGTYPE current="DHCP"/><WPS_CONFIRM_NEEDED current="false"/>
<WIFIDIRECT current="ON"><WIFI_DIRECT_SSID current="ML-2160 Series"/><SECURITYKEY current="abcd"/></WIFIDIRECT>
</INFORMATION></PRINTERSETTINGSINFO></root>"""

SCAN_XML = b"""<?xml version="1.0" encoding="UTF-8"?>
<root><PRINTERSETTINGSINFO><INFORMATION><SCANED_LIST_NUM current="2"/></INFORMATION>
<INFORMATION><SSID current="TestNet"/><OPMODE current="Infrastructure"/><CHANNEL current="6"/>
<SECURITY current="WPA2"/><ENCRYPTION current="AES"/><LINK_QUALITY current="Good"/></INFORMATION>
<INFORMATION><SSID current="OtherNet"/><OPMODE current="Infrastructure"/><CHANNEL current="1"/>
<SECURITY current="None"/><ENCRYPTION current="None"/><LINK_QUALITY current="Low"/></INFORMATION>
</PRINTERSETTINGSINFO></root>"""


class PanelTests(unittest.TestCase):
    def test_parse_status(self):
        st = panel._normalize_status(panel._parse_status_xml(STATUS_XML))
        self.assertTrue(st["connected"])
        self.assertEqual(st["ssid"], "TestNet")
        self.assertEqual(st["ip"], "192.168.1.50")
        self.assertTrue(st["wifi_direct"]["enabled"])
        self.assertEqual(st["wifi_direct"]["ssid"], "ML-2160 Series")

    def test_parse_scan(self):
        nets = panel._parse_scan_xml(SCAN_XML)
        self.assertEqual([n["ssid"] for n in nets], ["TestNet", "OtherNet"])
        self.assertEqual(nets[0]["security"], "WPA2")
        self.assertEqual(nets[1]["security"], "None")

    def test_build_wlan_xml_wpa2(self):
        xml = panel.build_wlan_xml({
            "ssid": "TestNet",
            "security": "WPA2",
            "encryption": "AES",
            "password": "testpass",
            "channel": "6",
            "ip_mode": "DHCP",
        })
        self.assertIn('<SSID current="TestNet"/>', xml)
        self.assertIn('<SECURITY current="WPA2"/>', xml)
        self.assertIn('<ENCRYPTION current="AES"/>', xml)
        self.assertIn('<WPA_KEY current="testpass"/>', xml)
        self.assertIn('<IPSETTINGTYPE current="DHCP"/>', xml)

    def test_build_wlan_xml_escapes_and_static(self):
        xml = panel.build_wlan_xml({
            "ssid": "Casa & <WiFi>",
            "security": "WPA2",
            "encryption": "AES",
            "password": 'a"b&c<',
            "ip_mode": "Static",
            "ip": "192.168.1.50",
            "subnet": "255.255.255.0",
            "gateway": "192.168.1.1",
        })
        self.assertIn('current="Casa &amp; &lt;WiFi&gt;"', xml)
        self.assertIn('current="a&quot;b&amp;c&lt;"', xml)
        self.assertIn('<IPADDRESS current="192.168.1.50"/>', xml)
        self.assertIn('<SUBNET current="255.255.255.0"/>', xml)
        self.assertIn('<GATEWAY current="192.168.1.1"/>', xml)

    def test_build_wlan_validation(self):
        with self.assertRaises(ValueError):
            panel.build_wlan_xml({"ssid": ""})
        with self.assertRaises(ValueError):
            panel.build_wlan_xml({"ssid": "x", "security": "WPA2", "password": ""})
        with self.assertRaises(ValueError):
            panel.build_wlan_xml({"ssid": "x", "security": "WPA2", "password": "ok", "ip_mode": "Static"})

    def test_open_network(self):
        xml = panel.build_wlan_xml({"ssid": "OpenWiFi", "security": "Open"})
        self.assertIn('<SECURITY current="None"/>', xml)
        self.assertIn('<ENCRYPTION current="None"/>', xml)
        self.assertNotIn("WPA_KEY", xml)


if __name__ == "__main__":
    unittest.main()
