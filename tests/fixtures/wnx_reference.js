'use strict';

const input = JSON.parse(require('fs').readFileSync(0, 'utf8'));

function scaled(actual, target) {
    const damageRatio = (actual[0] + 0.67 * actual[3]) / (target[0] + 0.67 * target[3]);
    const damage = Math.max(0, Math.min(damageRatio - 0.22, (damageRatio - 0.22) / (1 - 0.22)));
    const frags = Math.max(0, Math.min(damage + 0.4, (actual[1] / target[1] - 0.12) / (1 - 0.12)));
    const spots = Math.max(0, Math.min(damage + 0.2, (actual[2] / target[2] - 0.38) / (1 - 0.38)));
    const raw = 750 * damage + 200 * frags + 50 * spots;
    return raw * (raw / 1000) ** 0.45;
}

const fields = ['damage', 'frags', 'spots', 'assist'];

function overall(rows) {
    const totals = [0, 0, 0, 0];
    const expected = [0, 0, 0, 0];
    rows.filter(row => row.expected).forEach(row => {
        fields.forEach((field, i) => {
            totals[i] += i === 3 ? row.assistance : row[field];
            expected[i] += row.battles * row.expected[field];
        });
    });
    return Math.round(scaled(totals, expected) * 1.65);
}

process.stdout.write(JSON.stringify({
    single: input.vectors.map(vector => Math.round(scaled(vector, fields.map(key => input.expected[key]))) * 1.65),
    overall: input.groups.map(overall)
}));
