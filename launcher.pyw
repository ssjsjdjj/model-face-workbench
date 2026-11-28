"""Silent local launcher: no browser, console, Photoshop, or message boxes."""
import logging
import sys
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DATA = ROOT / 'data'
LOGS = DATA / 'logs'
LOGS.mkdir(parents=True, exist_ok=True)
output = open(LOGS / 'launcher.log', 'a', encoding='utf-8', buffering=1)
sys.stdout = sys.stderr = output
logging.basicConfig(filename=LOGS / 'server.log', level=logging.INFO,
                    format='%(asctime)s %(levelname)s %(message)s')
try:
    from control import belongs_to, health
    status = health()
    if belongs_to(status, DATA):
        logging.info('This workbench is already running.')
    elif status:
        raise RuntimeError('8769端口正在运行另一个工作台，请先停止另一份工作台。')
    else:
        import PIL, numpy, psd_tools, requests
        error_file = ROOT / '启动失败说明.txt'
        if error_file.exists():
            error_file.unlink()
        from server import main
        sys.argv = [str(ROOT / 'server.py'), '--data', str(DATA), '--port', '8769']
        main()
except Exception:
    detail = traceback.format_exc()
    logging.error('Background startup failed:\n%s', detail)
    (ROOT / '启动失败说明.txt').write_text(
        '后台未能启动，未弹出窗口。请查看下方原因及 data/logs/launcher.log。\n'
        '本机需 Python 3.10+ 和 requirements.txt 中的依赖。\n\n' + detail,
        encoding='utf-8-sig')
finally:
    output.flush()
