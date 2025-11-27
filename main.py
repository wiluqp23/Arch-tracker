import sys
import argparse
import logging
from pathlib import Path

import gi
gi.require_version("Gtk", "3.0")
from gi.repository import Gtk

from ui.app_window import AppWindow
from daemon.sampler import (
    daemon_loop,
    setup_logging as setup_daemon_logging,
    write_pidfile,
    remove_pidfile,
    drop_privileges,
    DEFAULT_INTERVAL,
    DEFAULT_OUT,
    DEFAULT_PIDFILE,
    LOGFILE,
)
from utils.paths import ensure_dirs
from utils.logger import setup_logger

def main():
    """Main entry point for the application."""
    
    parser = argparse.ArgumentParser(description="Application Usage Tracker GTK")
    parser.add_argument("--daemon", action="store_true", help="Run in daemon sample mode (background JSONL)")
    parser.add_argument("--interval", "-i", type=int, default=DEFAULT_INTERVAL, help="Sample interval in seconds")
    parser.add_argument("--out", "-o", type=str, default=DEFAULT_OUT, help="Output JSONL file")
    parser.add_argument("--pidfile", type=str, default=DEFAULT_PIDFILE, help="PID file path")
    parser.add_argument("--once", action="store_true", help="Run a single sample and exit")
    parser.add_argument("--user", type=str, default=None, help="Drop root privileges to this user after binding resources")
    parser.add_argument("--log", type=str, default=LOGFILE, help="Log file path for daemon")
    
    args = parser.parse_args()

    ensure_dirs()

    if args.daemon:
        daemon_logger = setup_daemon_logging(args.log)
        pidfile = args.pidfile
        try:
            write_pidfile(pidfile)
        except Exception as e:
            daemon_logger.warning("Could not write pidfile %s: %s", pidfile, e)

        if args.user:
            try:
                drop_privileges(args.user)
                daemon_logger.info("Dropped privileges to user %s", args.user)
            except Exception as e:
                daemon_logger.error("Could not drop privileges: %s", e)
        
        try:
            out_file = Path(args.out)
            daemon_loop(args.interval, out_file, daemon_logger, run_once=args.once)
        finally:
            remove_pidfile(pidfile)
    else:
        logger = setup_logger()
        logger.info("Starting App Tracker GUI")
        win = AppWindow()
        win.connect("destroy", Gtk.main_quit)
        win.show_all()
        Gtk.main()

if __name__ == "__main__":
    main()