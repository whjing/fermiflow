"""Small reusable helpers for fermiflow workflows."""

import faulthandler
import logging
from datetime import datetime
from pathlib import Path


# 让终端和文件共用日志格式，重新配置时移除旧处理器。
# Reset handlers so console and file logs do not accumulate duplicates.
def configure_logger(logger, log_dir, basename, *, file_level=logging.DEBUG,
                     stream_level=logging.INFO):
    """Attach timestamped file and terminal handlers to ``logger``."""
    log_dir = Path(log_dir).expanduser().resolve()
    log_dir.mkdir(parents=True, exist_ok=True)
    basename = Path(basename).name.removesuffix(".log")
    log_file = log_dir / f"{basename}_{datetime.now():%Y%m%d_%H%M%S}.log"

    for handler in logger.handlers[:]:
        logger.removeHandler(handler)
        handler.close()
    logger.setLevel(logging.DEBUG)
    logger.propagate = False

    formatter = logging.Formatter(
        "%(asctime)s | %(levelname)-8s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    file_handler = logging.FileHandler(log_file, encoding="utf-8")
    file_handler.setLevel(file_level)
    stream_handler = logging.StreamHandler()
    stream_handler.setLevel(stream_level)

    for handler in (file_handler, stream_handler):
        handler.setFormatter(formatter)
        logger.addHandler(handler)

    faulthandler.enable(file=file_handler.stream)
    return log_file


# 在流程边界记录异常，便于从日志定位失败步骤。
# Log exceptions at the workflow boundary for diagnosis.
def run_with_error_logging(main, logger, basename):
    """Log a workflow failure with its traceback and return a nonzero status."""
    try:
        main()
    except (Exception, KeyboardInterrupt):
        if not logger.handlers:
            try:
                log_file = configure_logger(logger, "../logs", basename)
                logger.info("Log file: %s", log_file)
            except OSError as error:
                logger.error("Could not open the fallback log: %s", error)
        logger.exception("Workflow stopped")
        return 1
    return 0


# 在启动计算前检查所需文件。
# Check required files before running tools.
def require_file(path, label):
    """Return an existing file as an absolute Path."""
    path = Path(path).expanduser().resolve()
    if not path.is_file():
        raise FileNotFoundError(f"{label} not found: {path}")
    return path


# 用项目参数展开路径模板。
# Expand path placeholders from the project context.
def render_path(template, context):
    """Expand a ``str.format`` path template without resolving it."""
    return Path(str(template).format(**context)).expanduser()
