# -*- coding: utf-8 -*-
"""WNX formula and expected values supplied by the statistics cache."""
from datetime import datetime
import hashlib
import json
import math
import struct

from driftkings.common.utils.compat import integer_types, number_types, string_types
from driftkings.common.utils.numbers import nonnegative_number as number

SOURCE_URL = 'https://api.tomato.gg/api/wnx/wnx-expected-values.json'
FORMULA_ID = 'tomato-wnx-750-200-50-v1'
ASSISTANCE_POLICY = 'radio-track-stun-sum-v1'
FIELDS = ('damage', 'frags', 'spots', 'assist')
_expected = {}
_identity = None
_revision = 0


def valid_reference(document):
    data = document.get('data') if isinstance(document, dict) else None
    if not isinstance(data, dict) or not data:
        return False
    for ident, expected in data.items():
        if not str(ident).isdigit() or int(ident) <= 0 or not isinstance(expected, dict):
            return False
        values = [number(expected.get(key)) for key in ('damage', 'frags', 'spots', 'assist')]
        if None in values or min(values[:3]) <= 0:
            return False
    return True


def calculation_hash(data):
    """Hash sorted decimal IDs and four IEEE-754 binary64 values per row."""
    digest = hashlib.sha256()
    for ident in sorted(data, key=lambda key: (int(key), key)):
        digest.update((str(ident) + ':').encode('ascii'))
        values = [number(data[ident][field]) or 0.0 for field in FIELDS]
        digest.update(struct.pack('>4d', *values))
    return digest.hexdigest()


def normalize_reference(body, headers=None, minimum=500):
    response = json.loads(body.decode('utf-8-sig'))
    meta = response.get('meta') if isinstance(response, dict) else None
    if not isinstance(meta, dict) or meta.get('status') != 'good' or not (
            isinstance(meta.get('updated'), string_types) and meta['updated']):
        raise ValueError('Invalid WNX response metadata')
    rows = response.get('data')
    if not isinstance(rows, list) or len(rows) < minimum:
        raise ValueError('Incomplete WNX dataset')

    data, fallbacks = {}, []
    publisher_fields = ('expected_damage', 'expected_frags', 'expected_spots', 'expected_assistance')
    for row in rows:
        ident = row.get('tank_id') if isinstance(row, dict) else None
        if isinstance(ident, bool) or not isinstance(ident, integer_types) or ident <= 0 or str(ident) in data:
            raise ValueError('Invalid or duplicate WNX vehicle ID')
        values = [row.get(field) for field in publisher_fields]
        if not all(isinstance(value, number_types) and number(value) is not None for value in values):
            raise ValueError('Invalid WNX expected value')
        if min(values[:3]) <= 0 or not isinstance(row.get('is_fallback'), bool):
            raise ValueError('Invalid WNX denominator or fallback flag')
        data[str(ident)] = dict(zip(FIELDS, map(float, values)))
        if row['is_fallback']:
            fallbacks.append(ident)

    metadata = dict(schema_version=1, source_url=SOURCE_URL,
                    publisher_response_timestamp=meta['updated'],
                    retrieved_at=datetime.utcnow().isoformat() + 'Z',
                    raw_sha256=hashlib.sha256(body).hexdigest(),
                    calculation_sha256=calculation_hash(data),
                    formula_id=FORMULA_ID, assistance_policy=ASSISTANCE_POLICY,
                    assistance_policy_verified=False, fallback_vehicle_ids=sorted(fallbacks))
    for field, header in (('etag', 'ETag'), ('last_modified', 'Last-Modified')):
        value = headers.get(header) if headers is not None else None
        if value:
            metadata[field] = value
    return {'source': SOURCE_URL, 'data': data, 'metadata': metadata}


def set_reference(document):
    global _expected, _identity, _revision
    if not valid_reference(document):
        raise ValueError('Invalid WNX expected values')
    data = document['data']
    identity = (calculation_hash(data), FORMULA_ID, ASSISTANCE_POLICY)
    if identity != _identity:
        _expected = dict((ident, dict((field, number(row[field])) for field in FIELDS))
                         for ident, row in data.items())
        _identity = identity
        _revision += 1


def reference_revision():
    return _revision


def calculate(damage, frags, spots, assistance, expected, overall=False):
    """Single-vehicle calculator rounding matches Tomato.gg; totals use its overall rounding."""
    if not isinstance(expected, dict):
        return None
    actual = [number(value) for value in (damage, frags, spots, assistance)]
    exp = [number(expected.get(key)) for key in ('damage', 'frags', 'spots', 'assist')]
    if None in actual or None in exp or exp[0] <= 0 or exp[1] <= 0 or exp[2] <= 0:
        return None
    try:
        ratio = (actual[0] + .67 * actual[3]) / (exp[0] + .67 * exp[3])
        d = max(0.0, min(ratio - .22, (ratio - .22) / .78))
        f = max(0.0, min(d + .4, (actual[1] / exp[1] - .12) / .88))
        s = max(0.0, min(d + .2, (actual[2] / exp[2] - .38) / .62))
        raw = 750 * d + 200 * f + 50 * s
        scaled = raw * (raw / 1000.0) ** .45
        result = math.floor(scaled * 1.65 + .5) if overall else math.floor(scaled + .5) * 1.65
        return result if not math.isnan(result) and not math.isinf(result) else None
    except (OverflowError, ZeroDivisionError, ValueError):
        return None


def calculate_overall(records):
    """Aggregate matched per-tank totals and battle-weighted expectations before calculating."""
    actual, exp = [0.0] * 4, [0.0] * 4
    for record in records:
        battles = number(record.get('battles'))
        expected = record.get('expected')
        if not battles or not isinstance(expected, dict):
            continue
        values = [number(record.get(key)) for key in ('damage', 'frags', 'spots', 'assistance')]
        targets = [number(expected.get(key)) for key in ('damage', 'frags', 'spots', 'assist')]
        if None in values or None in targets or min(targets[:3]) <= 0:
            continue
        for index in range(4):
            actual[index] += values[index]
            exp[index] += battles * targets[index]
    return calculate(*(actual + [dict(zip(('damage', 'frags', 'spots', 'assist'), exp)), True]))


def get_expected(vehicle_id):
    return _expected.get(str(vehicle_id))


def account_from_tanks(tanks, battles):
    """Use random-only counters and require complete weights and assistance coverage."""
    records, count = [], 0
    for tank in tanks:
        stats = tank.get('statistics', {})
        played = number(stats.get('battles'))
        if not played:
            continue
        expected = get_expected(tank.get('tank_id'))
        required = [number(stats.get(key)) for key in ('damage_dealt', 'frags', 'spotted',
                    'radio_assisted_damage', 'track_assisted_damage', 'stun_assisted_damage')]
        if expected is None or None in required:
            return None
        records.append({'battles': played, 'expected': expected, 'damage': required[0],
                        'frags': required[1], 'spots': required[2], 'assistance': sum(required[3:])})
        count += played
    return calculate_overall(records) if count and count == number(battles) else None
