"""Host-free tests of the CI diagnostic harness, not functional RDP evidence."""
import asyncio
from datetime import datetime, timedelta, timezone
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import prove_clientflow_native_rdp_functional_ci as ci


class DiagnosticHarnessTests(unittest.TestCase):
    def test_certificate_must_be_complete_unique_and_parseable(self):
        key = ec.generate_private_key(ec.SECP256R1())
        name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "ci-only")])
        now = datetime.now(timezone.utc)
        cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name)
                .public_key(key.public_key()).serial_number(1)
                .not_valid_before(now - timedelta(minutes=1))
                .not_valid_after(now + timedelta(minutes=1)).sign(key, hashes.SHA256()))
        pem = cert.public_bytes(serialization.Encoding.PEM)
        expected = cert.fingerprint(hashes.SHA256()).hex()
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "shadow.crt"
            self.assertIsNone(ci.certificate_fingerprint(path))
            for broken in (pem[:len(pem)//2], pem + pem, b"not a certificate"):
                path.write_bytes(broken)
                self.assertIsNone(ci.certificate_fingerprint(path))
            for valid in (pem, pem + b"\nPublic certificate description\n"):
                path.write_bytes(valid)
                self.assertEqual(ci.certificate_fingerprint(path), expected)

    def test_platform_adapter_preserves_actual_input_challenge_and_source(self):
        source = ci.ROOT / "client/runtime/clientflow_runtime"
        original = (source / "native_rdp_input_surface.py").read_bytes()
        with tempfile.TemporaryDirectory() as directory:
            path = ci.prepare_surface(Path(directory))
            copied = path.read_text()
            self.assertIn('def _wayland_display(): return "ci-x11-unused"', copied)
            self.assertIn('print("CI_GTK_CALLBACK", action.__name__', copied)
            self.assertIn('if not ready or not focused_surface()', copied)
            self.assertIn('advanced = action(*args)', copied)
            self.assertIn('if code==0 and ready and completed:', copied)
            self.assertEqual((path.parent / "native_rdp_input_challenge.py").read_bytes(),
                             (source / "native_rdp_input_challenge.py").read_bytes())
            compile(copied, str(path), "exec")
        self.assertEqual((source / "native_rdp_input_surface.py").read_bytes(), original)

    def test_unadmitted_wire_cannot_produce_a_receipt(self):
        async def run():
            with patch.object(ci, "root_sealer", return_value=None):
                wire = ci.FunctionalWire({}, None, "a" * 64, None, {})
            for message, error in (({"type": "open"}, "test_open_order"),
                                   ({"type": "begin"}, "test_begin_order"),
                                   ({"type": "qualification_complete"}, "test_completion_order"),
                                   ({"type": "result", "browser": {}}, "test_result_order"),
                                   ({"type": "browser_closed"}, "test_closed_order")):
                with self.assertRaisesRegex(RuntimeError, error):
                    await wire.send(message)
            self.assertFalse(wire.completed or wire.browser_closed or wire.mapped)
            self.assertIsNone(wire.result)
            await wire.close()
        asyncio.run(run())

    def test_private_socket_roundtrip_and_unsolicited_completion_denied(self):
        async def run():
            with tempfile.TemporaryDirectory() as directory:
                sock = Path(directory) / "fixture.sock"
                closed = asyncio.Event()

                async def echo(reader, writer):
                    try:
                        message = await reader.readexactly(4)
                        writer.write(message[::-1])
                        await writer.drain()
                        await reader.read()
                    finally:
                        writer.close()
                        await writer.wait_closed()
                        closed.set()

                server = await asyncio.start_unix_server(echo, str(sock))
                with patch.object(ci, "root_sealer", return_value=None):
                    wire = ci.FunctionalWire({}, sock, "a" * 64, None, {})
                async with server:
                    try:
                        with self.assertRaisesRegex(RuntimeError, "test_open_order"):
                            await wire.send({"type": "open"})
                        wire.envelope = {}
                        await wire.send({"type": "open"})
                        self.assertEqual(await wire.expect("ready"), {"type": "ready"})
                        await wire.send(b"test")
                        self.assertEqual(await asyncio.wait_for(wire.recv(), 3), b"tset")
                        self.assertEqual((wire.in_bytes, wire.out_bytes), (4, 4))
                        with self.assertRaisesRegex(RuntimeError, "test_completion_order"):
                            await wire.send({"type": "qualification_complete"})
                        with self.assertRaisesRegex(RuntimeError, "test_result_order"):
                            await wire.send({"type": "result", "browser": {}})
                        with self.assertRaisesRegex(RuntimeError, "test_closed_order"):
                            await wire.send({"type": "browser_closed"})
                        self.assertFalse(wire.completed or wire.browser_closed)
                        self.assertIsNone(wire.result)
                    finally:
                        await wire.close()
                        await asyncio.wait_for(closed.wait(), 3)
        asyncio.run(run())


if __name__ == "__main__":
    unittest.main()
