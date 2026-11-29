// Mirrors python/tests/test_artifacts.py's name-safety and manifest cases:
// the same inputs must get the same verdicts in both languages, because
// each side independently decides which figs/*.svg files Knuth owns and
// may delete.
import assert from 'node:assert/strict';
import { figureRefs, isFigureName, isSafeFigureName, manifestText, parseOwnedFigureNames, unnamedFigures } from './artifacts.ts';

// An unnamed figure's name is its drawing's: never a variable's, always a
// file Knuth may write and own (test_run.py holds the engine to the same).
assert.equal(isSafeFigureName('fig-0a1b2c3d'), false);
assert.equal(isFigureName('fig-0a1b2c3d'), true);
for (const name of ['fig-0a1b2c3', 'fig-0A1B2C3D', 'fig-0a1b2c3d4', 'figure-0a1b2c3d', '../fig-0a1b2c3d']) {
  assert.equal(isFigureName(name), false, name);
}
assert.deepEqual(parseOwnedFigureNames(manifestText(['fig', 'fig-0a1b2c3d'])), new Set(['fig', 'fig-0a1b2c3d']));
assert.ok(manifestText(['fig', 'fig-0a1b2c3d']).indexOf('fig-0a1b2c3d') < manifestText(['fig', 'fig-0a1b2c3d']).indexOf('figs/fig.svg'));
const lines = '# %%\nplot()\n#-> 3\n#-> figs/growth.svg\n#-> figs/fig-0a1b2c3d.svg\n#-> figs/../x.svg\n# figs/no.svg\n#-> figs/growth.svg\n';
assert.deepEqual(figureRefs(lines), ['figs/growth.svg', 'figs/fig-0a1b2c3d.svg']);
assert.deepEqual(unnamedFigures(lines), ['fig-0a1b2c3d']);

// test_portable_figure_names
for (const name of ['fig', 'plot_2', 'café', 'Διάγραμμα']) {
  assert.equal(isSafeFigureName(name), true, `portable: ${name}`);
}

// test_unsafe_figure_names_are_rejected
for (const name of ['', '_private', '../escape', 'a/b', '.', 'CON', 'Lpt9', 'é', 'x'.repeat(129)]) {
  assert.equal(isSafeFigureName(name), false, `unsafe: ${JSON.stringify(name)}`);
}

// test_manifest_parser_fails_closed
assert.deepEqual(
  parseOwnedFigureNames(manifestText(['fig', 'café'])),
  new Set(['fig', 'café']),
);
assert.deepEqual(
  parseOwnedFigureNames('{"version": 1, "figures": ["figs/../owned.svg"]}'),
  new Set(),
);
assert.deepEqual(
  parseOwnedFigureNames(JSON.stringify({ version: 999, figures: ['figs/fig.svg'] })),
  new Set(),
);
assert.deepEqual(parseOwnedFigureNames('not json'), new Set());
assert.deepEqual(parseOwnedFigureNames('{"version": 1, "figures": "figs/fig.svg"}'), new Set());

console.log('artifacts.test: all assertions passed');
