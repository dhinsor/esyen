"""
py2app setup for Esyen — menu bar app

Build:
    .venv/bin/python setup.py py2app

Output: dist/Esyen.app
"""

from setuptools import setup

APP = ['esyen.py']
DATA_FILES = ['esyen-app-icon.png']

OPTIONS = {
    'iconfile': 'esyen.icns',
    'plist': {
        'CFBundleName': 'Esyen',
        'CFBundleDisplayName': 'Esyen',
        'CFBundleIdentifier': 'com.pondnarongrit.esyen',
        'CFBundleVersion': '1.0.0',
        'CFBundleShortVersionString': '1.0.0',
        # LSUIElement = menu bar app — ไม่มี dock icon, ไม่ใน cmd+tab
        # (เปลี่ยนเป็น False ถ้าอยากให้แสดงใน dock)
        'LSUIElement': True,
        'NSHumanReadableCopyright': '© 2026 Pond Narongrit',
        # CFBundleIconFile ที่จะใช้ตอน app launch (ตรงกับ iconfile)
        'CFBundleIconFile': 'esyen.icns',
    },
    'packages': ['rumps'],
    'includes': ['AppKit', 'Foundation', 'objc'],
    # 'argv_emulation': False — สำคัญสำหรับ menu bar app บน macOS ใหม่ ๆ
    'argv_emulation': False,
}

setup(
    app=APP,
    name='Esyen',
    data_files=DATA_FILES,
    options={'py2app': OPTIONS},
    setup_requires=['py2app'],
)
