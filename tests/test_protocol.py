from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from intuiarch.protocol import ProtocolError, check_rtl, decode, safe_file


class Contract(unittest.TestCase):
    def test_reject_non_rtl(self):
        for text in (b'$finish;', b'$display("PASS");', b"\x60include \"case.sv\"",
                     b"module tb; endmodule", b"assign q=tb.internal;", b"force clk=1;"):
            with self.subTest(text=text), self.assertRaises(ProtocolError):
                check_rtl(text)
        check_rtl(b"// $display / /* ignored */\n wire [$clog2(3)-1:0] okay;")

    def test_json_rejects_ambiguous_values(self):
        for data in ('{"a":1,"a":1}', 'NaN', 'Infinity', '-Infinity', '1e999', b"\xff"):
            with self.subTest(data=data), self.assertRaises(ProtocolError):
                decode(data)

    def test_regular_files_within_limit(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "design.sv").write_bytes(b"module dut; endmodule")
            data = (root / "design.sv").read_bytes()
            self.assertEqual(safe_file(root, "design.sv", len(data)), data)
            (root / "empty").touch()
            (root / "link").symlink_to(root / "design.sv")
            for name in ("link", "missing", "empty", "design.sv"):
                with self.subTest(name=name), self.assertRaises(ProtocolError):
                    safe_file(root, name, len(data) - 1 if name == "design.sv" else len(data))
