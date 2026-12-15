# 让 python -m fermiflow 和命令行工具共用同一入口。
# Use the same CLI entry point for python -m fermiflow.
from .cli import main

if __name__ == "__main__":
    main()
