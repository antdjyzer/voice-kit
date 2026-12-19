"""Compile a voice session exclusively from the service's captured policy."""
import json
import re
from pathlib import Path

from .query_schema import PARAMETERS

ROOT = Path(__file__).resolve().parent
HANDLERS = frozenset({'family_calendar', 'ask_henry'})
PROFILES = ('owner', 'household', 'guest')
INTERFACES = {'browser': 'website', 'android': 'echo', 'echo': 'echo'}
ENVIRONMENTS = ('live', 'staging')


def validate(policy):
    if set(policy) != {'profiles', 'devices'} or not isinstance(policy['devices'], dict):
        raise ValueError('Expected profiles and devices')
    profiles = policy['profiles']
    if set(profiles) != set(PROFILES):
        raise ValueError('Expected Owner, Household and Guest profiles')
    for name, tools in profiles.items():
        if (not isinstance(tools, list) or len(set(tools)) != len(tools)
                or not set(tools) <= HANDLERS):
            raise ValueError(f'Invalid tool allowlist for {name}')
        if 'ask_henry' in tools and name != 'owner':
            raise ValueError('Only Owner can use Henry')
    for key, device in policy['devices'].items():
        if (set(device) != {'name', 'environment', 'interface', 'room', 'profile'}
                or not re.fullmatch('[a-z0-9][a-z0-9-]{0,47}', key)
                or device['interface'] not in INTERFACES
                or device['environment'] not in ENVIRONMENTS or device['profile'] not in profiles
                or not all(re.fullmatch(r"[\w .’'()-]{1,60}", device[k]) and device[k].strip()
                           for k in ('name', 'room'))):
            raise ValueError(f'Invalid device: {key}')
    return policy


def read_policy(root=ROOT):
    return validate(json.loads((root / 'profiles.json').read_text(encoding='utf-8')))


def read_prompts(root=ROOT):
    keys = ['jarvis', 'luna', 'tools/henry', 'tools/family', 'tools/family-live', *(f'profiles/{p}' for p in PROFILES)]
    return {k: (root / 'prompts' / f'{k}.md').read_text(encoding='utf-8') for k in keys}


def compile_voice(models, policy, catalog, prompts, profile, room=''):
    """Used by both runtime transports and the admin preview. No private runtime state."""
    validate(policy)
    if set(catalog) != HANDLERS or not all(isinstance(v, str) and v.strip() for v in catalog.values()):
        raise ValueError('Tool catalog must match implemented handlers with non-empty descriptions')
    for key in ('live', 'responses', 'voice'):
        if not re.fullmatch(r'[a-zA-Z0-9._-]{1,80}', models[key]):
            raise ValueError(f'Invalid model setting: {key}')
    if not all(isinstance(v, str) and v.strip() for v in prompts.values()):
        raise ValueError('Instructions cannot be empty')
    names = policy['profiles'][profile]
    instructions = [prompts['jarvis'].strip(), prompts['profiles/' + profile].strip()]
    if room:
        instructions.append('Device room: ' + room)
    luna = prompts['luna'].strip()
    if 'family_calendar' in names:
        instructions.append(prompts['tools/family-live'].strip())
        luna += '\n\n' + prompts['tools/family'].strip()
    capabilities = [f'- {name}: {catalog[name].strip()}' for name in names]
    listing = '\n'.join(capabilities) or 'None. Do not delegate.'
    if '{{capabilities}}' in instructions[0]:
        instructions[0] = instructions[0].replace('{{capabilities}}', listing)
    else:
        instructions.append('Backend tools:\n' + listing)
    tools = [{'type': 'function', 'name': name, 'description': catalog[name].strip(),
              'strict': True, 'parameters': PARAMETERS if name == 'family_calendar' else {
                  'type': 'object', 'properties': {}, 'required': [], 'additionalProperties': False}}
             for name in names]
    return {
        'live': {'model': models['live'], 'voice': models['voice'],
                 'instructions': '\n\n'.join(instructions)},
        'responses': {'model': models['responses'], 'instructions': luna,
                      'tools': tools, 'tool_choice': 'auto', 'parallel_tool_calls': False},
    }


def load_voice(surface, root=ROOT, *, profile='owner', room='', policy=None):
    if surface not in ('echo', 'website'):
        raise ValueError('Unknown voice surface')
    return compile_voice(json.loads((root / 'models.json').read_text()),
                         read_policy(root) if policy is None else policy,
                         json.loads((root / 'tools.json').read_text()),
                         read_prompts(root), profile, room)
