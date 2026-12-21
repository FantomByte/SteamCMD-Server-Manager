import sys

if __name__ == "__main__":
    if sys.argv[1:2] == ["--service-ops"]:
        from manager.services import elevated_entry
        elevated_entry(sys.argv[2], sys.argv[3])
    elif sys.argv[1:2] == ["--ctrl-c"]:
        from manager.servers import send_ctrl_c
        sys.exit(send_ctrl_c(int(sys.argv[2])))
    elif sys.argv[1:2] == ["--type"]:
        from manager.services import type_in_console
        sys.exit(type_in_console(int(sys.argv[2]), sys.argv[3]))
    elif sys.argv[1:2] == ["--scheduled-update"]:
        from manager import auto_update, paths
        paths.leave_children_alone()
        sys.exit(auto_update.run_scheduled())
    elif sys.argv[1:2] == ["--scheduled-restart"]:
        from manager import paths, restarts
        paths.leave_children_alone()
        sys.exit(restarts.run_scheduled())
    elif sys.argv[1:2] == ["--status-server"]:
        from manager import paths, status
        paths.leave_children_alone()
        sys.exit(status.serve())
    elif sys.argv[1:2] == ["--web-portal"]:
        from manager import paths, portal
        paths.leave_children_alone()
        sys.exit(portal.serve())
    elif sys.argv[1:2] == ["--care"]:
        from manager import care_task, paths
        paths.leave_children_alone()
        sys.exit(care_task.serve())
    elif sys.argv[1:2] == ["--self-test"]:
        from manager.ui import self_test
        sys.exit(self_test(sys.argv[2]))
    else:
        from manager.ui import run
        sys.exit(run())
