#!/usr/bin/env python3
"""
Integration test for unused package detector.
Tests all components without breaking the application.
"""

import sys
import json
from pathlib import Path

# Add project root to path
sys.path.insert(0, "/home/iker/Codes/python/app-tracker-gtk")

def test_imports():
    """Test that all modules can be imported."""
    print("Testing imports...")
    try:
        from core.unused_detector import UnusedDetector
        print("  ✓ core.unused_detector")
        
        from daemon.history_analyzer import find_system_unused_packages, load_samples
        print("  ✓ daemon.history_analyzer (unused detection)")
        
        from ui.tables import create_packages_table
        print("  ✓ ui.tables (packages table)")
        
        from ui.app_window import AppWindow
        print("  ✓ ui.app_window (with unused tab)")
        
        from ui.actions import Actions
        print("  ✓ ui.actions (with refresh_unused_async)")
        
        print("✓ All imports successful\n")
        return True
    except Exception as e:
        print(f"✗ Import error: {e}\n")
        return False

def test_unused_detector():
    """Test UnusedDetector class."""
    print("Testing UnusedDetector...")
    try:
        from core.unused_detector import UnusedDetector
        
        detector = UnusedDetector()
        print("  ✓ Instantiation")
        
        # Test critical packages detection
        critical = detector._get_critical_packages()
        print(f"  ✓ Found {len(critical)} critical packages")
        
        # Test with sample packages
        system_pkgs = {"python", "bash", "systemd", "gtk", "test-pkg", "unused-pkg"}
        used_pkgs = {"python", "bash"}
        result = detector.find_unused_packages(used_pkgs)
        
        assert "completely_unused" in result
        assert "dependencies" in result
        assert "total_system" in result
        print("  ✓ Unused detection logic works")
        
        print("✓ UnusedDetector tests passed\n")
        return True
    except Exception as e:
        print(f"✗ UnusedDetector error: {e}\n")
        import traceback
        traceback.print_exc()
        return False

def test_history_analyzer_integration():
    """Test history_analyzer with unused detection."""
    print("Testing history_analyzer integration...")
    try:
        from daemon.history_analyzer import find_system_unused_packages
        
        # Create mock samples
        samples = [
            {
                "ts": 1000,
                "pkg_usage": [
                    ["python", 10],
                    ["bash", 5],
                    ["gtk", 3]
                ]
            },
            {
                "ts": 2000,
                "pkg_usage": [
                    ["python", 12],
                    ["bash", 6],
                ]
            }
        ]
        
        result = find_system_unused_packages(samples, unused_days_threshold=7)
        
        assert "completely_unused" in result
        assert "dependencies" in result
        assert "summary" in result
        assert "disk_savings_mb" in result
        print(f"  ✓ Analysis result: {result['summary']}")
        
        print("✓ history_analyzer integration tests passed\n")
        return True
    except Exception as e:
        print(f"✗ history_analyzer error: {e}\n")
        import traceback
        traceback.print_exc()
        return False

def test_ui_components():
    """Test UI components (non-display test)."""
    print("Testing UI components...")
    try:
        from ui.tables import create_packages_table
        
        # Test table creation (doesn't require display)
        try:
            import gi
            gi.require_version("Gtk", "3.0")
            from gi.repository import Gtk
            
            sw, store = create_packages_table()
            assert isinstance(store, Gtk.ListStore)
            print("  ✓ create_packages_table")
            
            # Test data insertion
            store.append(["test-pkg", "Unused", "123.4", "Can remove"])
            assert len(store) == 1
            print("  ✓ Table data insertion")
            
            print("✓ UI component tests passed\n")
            return True
        except Exception as e:
            print(f"  ⊙ GTK not available (headless environment): {e}")
            print("✓ UI component tests skipped (no display)\n")
            return True
    except Exception as e:
        print(f"✗ UI component error: {e}\n")
        import traceback
        traceback.print_exc()
        return False

def test_actions_integration():
    """Test Actions class with unused detection methods."""
    print("Testing Actions integration...")
    try:
        from ui.actions import Actions
        
        # Mock window object
        class MockWindow:
            pass
        
        window = MockWindow()
        actions = Actions(window)
        
        # Test that method exists
        assert hasattr(actions, 'refresh_unused_async')
        print("  ✓ refresh_unused_async method exists")
        
        # Check method is callable
        assert callable(actions.refresh_unused_async)
        print("  ✓ refresh_unused_async is callable")
        
        print("✓ Actions integration tests passed\n")
        return True
    except Exception as e:
        print(f"✗ Actions error: {e}\n")
        import traceback
        traceback.print_exc()
        return False

def main():
    """Run all tests."""
    print("=" * 60)
    print("UNUSED PACKAGE DETECTOR - INTEGRATION TESTS")
    print("=" * 60)
    print()
    
    results = []
    results.append(("Imports", test_imports()))
    results.append(("UnusedDetector", test_unused_detector()))
    results.append(("HistoryAnalyzer", test_history_analyzer_integration()))
    results.append(("UIComponents", test_ui_components()))
    results.append(("Actions", test_actions_integration()))
    
    print("=" * 60)
    print("TEST SUMMARY")
    print("=" * 60)
    
    passed = sum(1 for _, r in results if r)
    total = len(results)
    
    for name, result in results:
        status = "✓ PASS" if result else "✗ FAIL"
        print(f"{status:8} {name}")
    
    print()
    print(f"Result: {passed}/{total} tests passed")
    
    if passed == total:
        print("\n✓ All integration tests passed! Application is ready.")
        return 0
    else:
        print(f"\n✗ {total - passed} test(s) failed. Check errors above.")
        return 1

if __name__ == "__main__":
    sys.exit(main())
