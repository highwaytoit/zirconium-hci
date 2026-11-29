import importlib.util
import pathlib
import unittest

root = pathlib.Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("hci_merge", root / "build-scripts/hci-merge-packages.py")
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


def doc(packages, prefix="[Content]\nPackages=\n"):
    return (prefix + "".join(f"    {p}\n" for p in packages)).encode()


class PackageMergeTests(unittest.TestCase):
    def test_concurrent_package_additions(self):
        base = doc(["fuse", "gvfs-gphoto2", "hplip"])
        ours = doc(["fuse", "gvfs-afc", "gvfs-gphoto2", "hplip"])
        theirs = doc(["fuse", "gutenprint-cups", "gvfs-gphoto2", "hplip"])
        merged, added, removed = module.merge(base, ours, theirs)
        self.assertEqual(merged, doc(["fuse", "gutenprint-cups", "gvfs-afc", "gvfs-gphoto2", "hplip"]))
        self.assertEqual(added, {"gvfs-afc"})
        self.assertEqual(removed, set())

    def test_hci_removals_take_precedence(self):
        base = doc(["hyfetch", "nautilus", "tailscale"])
        ours = doc(["tailscale", "virt-manager"])
        theirs = doc(["hyfetch", "nautilus", "tailscale", "zbar"])
        merged, added, removed = module.merge(base, ours, theirs)
        self.assertEqual(merged, doc(["tailscale", "virt-manager", "zbar"]))
        self.assertEqual(removed, {"hyfetch", "nautilus"})
        self.assertEqual(added, {"virt-manager"})

    def test_reject_non_package_changes(self):
        base = doc(["foo"])
        ours = doc(["foo", "bar"])
        theirs = doc(["foo", "baz"], "[Content]\nRemovePackages=nautilus\nPackages=\n")
        with self.assertRaisesRegex(ValueError, "Non-package"):
            module.merge(base, ours, theirs)

    def test_reject_complex_package_lines(self):
        with self.assertRaises(ValueError):
            module.merge(doc(["foo"]), doc(["foo"]), b"[Content]\nPackages=\n    foo extra\n")

    def test_path_allowlist(self):
        self.assertTrue(module.allowed("mkosi.profiles/base-desktop/mkosi.conf.d/fedora/mkosi.conf.d/base-desktop.conf"))
        self.assertFalse(module.allowed("mkosi.postinst.chroot"))
        self.assertFalse(module.allowed("mkosi.extra/usr/bin/anything"))
        self.assertFalse(module.allowed("cosign.pub"))


def dnf_doc(tokens, prefix="[main]\nmax_parallel_downloads=10\n"):
    return (prefix + "exclude=" + " ".join(tokens) + "\n").encode()


class DnfExcludeMergeTests(unittest.TestCase):
    def test_simple_scan_and_anaconda_regression(self):
        base = dnf_doc(["chrony", "PackageKit", "PackageKit-glib", "rsyslog*", "sssd*"])
        ours = dnf_doc(["chrony", "PackageKit", "rsyslog*", "sssd*"])
        theirs = dnf_doc(["PackageKit", "PackageKit-glib", "rsyslog*", "sssd*"])
        merged, added, removed = module.merge_dnf_excludes(base, ours, theirs)
        self.assertEqual(merged, dnf_doc(["PackageKit", "rsyslog*", "sssd*"]))
        self.assertEqual(added, set())
        self.assertEqual(removed, {"PackageKit-glib"})

    def test_independent_additions_and_removals(self):
        base = dnf_doc(["a", "b", "c"])
        ours = dnf_doc(["b", "c", "hci*"])
        theirs = dnf_doc(["a", "c", "upstream", "hci*"])
        merged, added, removed = module.merge_dnf_excludes(base, ours, theirs)
        self.assertEqual(merged, dnf_doc(["c", "upstream", "hci*"]))
        self.assertEqual(added, {"hci*"})
        self.assertEqual(removed, {"a"})

    def test_reject_changed_other_settings(self):
        base = dnf_doc(["a"])
        ours = dnf_doc(["a", "b"])
        theirs = dnf_doc(["a", "c"], "[main]\nmax_parallel_downloads=20\n")
        with self.assertRaisesRegex(ValueError, "Non-exclude"):
            module.merge_dnf_excludes(base, ours, theirs)

    def test_reject_ambiguous_syntax(self):
        for bad in (b"[main]\nexclude=a,a\n", b"[main]\nexclude=a a\n",
                    b"[main]\nexclude=a\nexclude=b\n", b"[main]\nexclude=a\nexcludepkgs=b\n",
                    b"[main]\nexclude=a\n  b\n", b"[main]\nexclude=a # comment\n",
                    b"[main]\nexclude=a\n[other]\n", b"[main]\nexclude=\n"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                module.parse_dnf_excludes(bad)

    def test_exact_path_allowlist(self):
        self.assertTrue(module.allowed(module.DNF_PATH))
        self.assertFalse(module.allowed("mkosi.extra/etc/dnf/dnf.conf"))
        self.assertFalse(module.allowed("mkosi.sandbox/etc/dnf/other.conf"))


if __name__ == "__main__":
    unittest.main()
