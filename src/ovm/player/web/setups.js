// Quick setups. Each starts from the normal settings and changes only what it
// names, so picking one always gives the same wall.
const SETUPS = [
  ['Relax', [
    ['Calm', 'Two slow rows gliding by', { mode: 'drift', lanes: 2, driftSpeed: 30, driftDir: 'left', speed: 0.75, color: 'warm', gap: 14, round: 14 }],
    ['Gallery', 'Large pictures that change gently', { mode: 'mosaic', mTiles: 6, dur: 18, gap: 16, round: 6, transLen: 1.8 }],
    ['Snapshots', 'Photos dropped on a table', { mode: 'collage', dur: 9, cov: 0.8, size: 0.32, vari: 0.25, trans: 'zoom', transLen: 0.8, round: 5, color: 'faded' }],
    ['Slow motion', 'Three tall videos at under half speed', { mode: 'columns', cols: 3, dur: 20, speed: 0.4, transLen: 2.5, gap: 0 }]]],
  ['Watch', [
    ['Cinema', 'Whole videos, one after another', { mode: 'one', dur: 0, fit: 'contain', titles: 'start', audio: 'big', gap: 0, transLen: 1.2 }],
    ['Highlights', 'Seven seconds from each video', { mode: 'one', dur: 7, startAt: 'random', audio: 'big', gap: 0, transLen: 0.3 }],
    ['Main event', 'One large video, four waiting', { mode: 'spotlight', small: 4, side: 'left', dur: 25, audio: 'big', titles: 'start', gap: 8 }],
    ['Silent film', 'Black and white in a soft frame', { mode: 'one', dur: 14, speed: 1.15, color: 'silent', fit: 'cover', gap: 26, round: 40, transLen: 1.5 }]]],
  ['Lively', [
    ['Busy', 'A pile of very short clips', { mode: 'collage', dur: 2.5, cov: 1.15, size: 0.26, vari: 0.6, trans: 'cut' }],
    ['Control room', 'Twelve screens with names', { mode: 'grid', gRows: 3, gCols: 4, dur: 10, gap: 3, trans: 'cut', titles: 'always', color: 'cool' }],
    ['Flip board', 'Every tile slides over at once', { mode: 'grid', gRows: 2, gCols: 4, dur: 6, sync: true, trans: 'slide', transLen: 0.7, gap: 4 }],
    ['Party', 'Jumps on the beat, bright colors', { mode: 'beat', bTiles: 7, every: 1, beatAll: false, bpm: 124, color: 'vivid', trans: 'zoom', gap: 4, pulse: true }]]],
  ['Trippy', [
    ['Dream', 'Movement leaves soft trails', { mode: 'echo', echo: 'trails', echoes: 7, delay: 0.12, speed: 0.75, dur: 20, color: 'faded' }],
    ['Tunnel', 'The video falls into itself', { mode: 'echo', echo: 'tunnel', echoes: 12, delay: 0.1, dur: 15, color: 'vivid' }]]],
];
