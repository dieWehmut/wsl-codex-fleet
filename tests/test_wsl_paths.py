import unittest

from wsl_paths import linux_path, valid_name


class LinuxPathTests(unittest.TestCase):
    def assert_rejected(self, paths):
        for path in paths:
            with self.subTest(path=path):
                with self.assertRaises(ValueError):
                    linux_path(path)

    def test_windows_paths_with_spaces_and_cjk(self):
        examples = {
            r"C:\Users\Alice Smith\My Documents\报告.docx":
                "/mnt/c/Users/Alice Smith/My Documents/报告.docx",
            "D:/项目/版本 1/文件.txt": "/mnt/d/项目/版本 1/文件.txt",
            r"Z:\Mixed\separators/数据": "/mnt/z/Mixed/separators/数据",
        }
        for source, expected in examples.items():
            with self.subTest(source=source):
                self.assertEqual(linux_path(source), expected)

    def test_windows_roots(self):
        self.assertEqual(linux_path("C:\\"), "/mnt/c")
        self.assertEqual(linux_path("d:/"), "/mnt/d")

    def test_valid_linux_paths_are_unchanged(self):
        paths = (
            "/",
            "/home/alice",
            "/home/Alice Smith/报告.txt",
            "/tmp/folder/",
            "/mnt/c/Windows/Systems",
        )
        for path in paths:
            with self.subTest(path=path):
                self.assertEqual(linux_path(path), path)

    def test_relative_and_traversal_paths_are_rejected(self):
        self.assert_rejected((
            "",
            ".",
            "..",
            "relative/path",
            "C:",
            r"C:relative",
            r"\Windows",
            r"C:\..\Windows",
            "C:/Users/../Alice",
            r"C:\Users\.\Alice",
            "/tmp/../etc",
            "/tmp/./file",
            "/home//alice",
        ))

    def test_unc_and_device_namespaces_are_rejected(self):
        self.assert_rejected((
            r"\\server\share\file",
            "//server/share/file",
            r"\\?\C:\Windows",
            r"\\.\NUL",
            "/\\server/share",
        ))

    def test_special_devices_are_rejected(self):
        self.assert_rejected((
            r"C:\NUL",
            r"C:\folder\nul.txt",
            r"D:\COM1\file",
            r"C:\CONIN$",
            "/dev",
            "/dev/null",
        ))

    def test_controls_and_ambiguous_windows_syntax_are_rejected(self):
        self.assert_rejected((
            "/tmp/a\nb",
            "C:\\bad\x00name",
            "/tmp/\x85",
            r"C:\file:stream",
            r"C:\bad*",
            r"C:\trailing.",
        ))

    def test_non_string_paths_raise_type_error(self):
        for value in (None, 1, b"C:\\tmp"):
            with self.subTest(value=value):
                with self.assertRaises(TypeError):
                    linux_path(value)


class DistributionNameTests(unittest.TestCase):
    def test_valid_names(self):
        for name in ("Ubuntu", "ubuntu-22.04", "a", "A_1.2-test", "0"):
            with self.subTest(name=name):
                self.assertTrue(valid_name(name))

    def test_invalid_names(self):
        names = (
            "",
            "-Ubuntu",
            ".Ubuntu",
            "_Ubuntu",
            "/Ubuntu",
            "Ubuntu/Test",
            "Ubuntu\\Test",
            "Ubuntu Test",
            "Ubuntu中文",
            "--help",
            "a\n",
        )
        for name in names:
            with self.subTest(name=name):
                self.assertFalse(valid_name(name))
        for value in (None, 1, b"Ubuntu"):
            with self.subTest(value=value):
                self.assertFalse(valid_name(value))


if __name__ == "__main__":
    unittest.main()
