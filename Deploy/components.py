"""Reviewable source boundaries for each independently installed component.

Directory entries include newly created files with the listed suffixes. A
single-file entry uses ``None``. Runtime state and credentials are absent.
"""

WEBSITE_PUBLIC = 'Website/public'
# Match the files Bridge serves. Tests and local browser settings stay private.
WEBSITE_ASSETS = ('index.html', 'app.js', 'manifest.webmanifest')


def component_specs(repo, echomuse):
    return {
        'website': {'repo': repo, 'inputs': [
            *[(f'{WEBSITE_PUBLIC}/{name}', None) for name in WEBSITE_ASSETS],
            ('Website/test_web_responses.js', None)]},
        'bridge': {'repo': repo, 'inputs': [
            ('Bridge', {'.py', '.sh', '.plist'}),
            ('Bridge/delegation_test_cases.json', None),
            ('Shared/calendar_today.py', None), ('Shared/test_calendar_today.py', None),
            ('Shared/readers/calendar', {'.py', '.lock'}),
            ('Shared/voice', {'.py', '.json', '.md'}), ('Shared/fast_home.py', None)]},
        'family-publisher': {'repo': repo, 'inputs': [
            ('Shared/publish_tablets_calendar.py', None),
            ('Shared/test_publish_tablets_calendar.py', None),
            ('Shared/com.jarvis.family-calendar-publisher.plist', None),
            ('Shared/calendar_today.py', None),
            ('Shared/readers/calendar', {'.py', '.lock'})]},
        'echo-adapter': {'repo': repo, 'inputs': [
            ('Echo', {'.py', '.js', '.mjs', '.txt'}), ('Bridge', {'.py'}),
            ('Bridge/delegation_test_cases.json', None),
            ('Shared', {'.py', '.ts', '.lock', '.txt'}),
            ('Shared/voice', {'.md', '.json'})]},
        'owner-relay': {'repo': repo, 'inputs': [
            *[(f'Echo/{name}', None) for name in ('relay.py', 'completion_recovery.py', 'freshness.py',
                 'owner_relay.py', 'owner_gateway.mjs', 'owner_service.py', 'relay-automation.js',
                 'test_owner_relay.py', 'test_relay.py', 'test_relay_automation.js')],
            ('Shared/voice/prompts/tools/henry.md', None),
            ('Shared/readers/student', {'.py', '.ts', '.lock', '.txt'})]},
        'tablet-proxy': {'repo': repo, 'inputs': [
            ('Android/proxy.py', None), ('Android/provision.py', None), ('Android/test_proxy.py', None)]},
        'android-apk': {'repo': repo, 'inputs': [
            ('Android/build.py', None), ('Android/AndroidManifest.xml', None),
            ('Android/src', {'.java'}), ('Android/tests', {'.java'}), ('Android/deps', {'.jar'})]},
        'echomuse': {'repo': echomuse, 'inputs': [
            *[(name, None) for name in ('Dockerfile', 'config.json', 'completion.wav',
                                        'rollback.sh', 'restore_live.sh')],
            ('.', {'.py'})]},
    }
