importScripts('beat.js');
onmessage = m => postMessage(Beat.detect(m.data.x, m.data.sr));
