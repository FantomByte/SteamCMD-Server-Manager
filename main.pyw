import sys

if __name__ == "__main__":
    if sys.argv[1:2] == ["--service-ops"]:
        from manager.services import elevated_entry
        elevated_entry(sys.argv[2], sys.argv[3])
    elif sys.argv[1:2] == ["--ctrl-c"]:
        from manager.servers import send_ctrl_c
        sys.exit(send_ctrl_c(int(sys.argv[2])))
    else:
        from manager.ui import run
        sys.exit(run())
