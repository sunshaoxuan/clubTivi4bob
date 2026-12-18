"""The one change accounts.py needs for the /admin console, as a checked text transformation.

accounts.py on ccnode is the commit 19f358a2 version (administrators by e-mail
allowlist); main carries a later rewrite that is not deployed. Both contain the
same three handlers for the old /admin page. This moves /admin to
admin_console.py by removing those handlers and including the console router
next to route review. Nothing else in the file changes, the allowlist included.

  python admin_console_accounts.py SOURCE OUTPUT   # e.g. git show 19f358a2:website/accounts.py
"""
import hashlib
import sys
from pathlib import Path

LIVE_SOURCE_COMMIT = '19f358a2'
OLD_PAGE = '''@router.get('/admin')
def admin_page():
    return FileResponse(BASE / 'account_admin.html', headers={'Cache-Control': 'no-store', 'X-Robots-Tag': 'noindex, nofollow',
                        'Content-Security-Policy': "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'",
                        'X-Content-Type-Options': 'nosniff', 'Referrer-Policy': 'no-referrer'})


@router.get('/admin/accounts.js')
def admin_script():
    return FileResponse(BASE / 'account_admin.js', media_type='text/javascript', headers={'Cache-Control': 'no-store'})


@router.get('/admin/accounts.css')
def admin_style():
    return FileResponse(BASE / 'account_admin.css', media_type='text/css')


'''
OLD_INCLUDE = '''# Administrator approval of replacement routes; its handlers check admin access per request.
from route_lead_review import router as _route_lead_router  # noqa: E402
router.include_router(_route_lead_router)
'''
NEW_INCLUDE = OLD_INCLUDE + '''# The /admin console page and its account views; handlers check admin access per request.
from admin_console import router as _admin_console_router  # noqa: E402
router.include_router(_admin_console_router)
'''


def transform(text):
    if text.count(OLD_PAGE) != 1 or text.count(OLD_INCLUDE) != 1 or 'admin_console' in text:
        raise ValueError('accounts.py is not the expected source')
    return text.replace(OLD_PAGE, '').replace(OLD_INCLUDE, NEW_INCLUDE)


if __name__ == '__main__':
    source, output = Path(sys.argv[1]), Path(sys.argv[2])
    data = transform(source.read_bytes().decode('utf-8').replace('\r\n', '\n')).encode('utf-8')
    output.write_bytes(data)
    print(hashlib.sha256(data).hexdigest())
