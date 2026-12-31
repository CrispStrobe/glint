import assert from 'node:assert/strict';
import createGlint from './glint.mjs';
const m = await createGlint();
const aac = process.argv[2] === 'ON';
assert.equal(m._glint_has_aac(), +aac);
assert.equal(m._glint_version(), 0xb00);
const ptr = m._malloc(32768 * 2 * 4);
const info = m._malloc(12);
if (!aac) {
  assert.equal(m._stream_open(1,48000,1,128),0);
  assert.equal(m._glint_aac_dec_create(),0);
  assert.equal(m._glint_encode_audio(ptr,128,1,48000,1,128,-1,1,info),0);
}
for (const fmt of aac ? [0,1,2] : [0,2]) {
  for (const channels of [1,2]) {
    const total = channels === 1 ? 48000 : 96037;
    const stream = m._stream_open(fmt,48000,channels,128);
    assert.ok(stream);
    const blocks = [];
    const read = n => {
      assert.ok(n >= 0);
      const start = m._stream_data(stream);
      return Buffer.from(m.HEAPU8.subarray(start,start+n));
    };
    for (let i=0; i<total;) {
      const n = Math.min(16381,total-i);
      for(let j=0;j<n*channels;j++) m.HEAPF32[(ptr>>2)+j] = .25*Math.sin((i+Math.floor(j/channels))*.05);
      i+=n;
      blocks.push(read(m._stream_push(stream,ptr,n,+(i===total))));
    }
    if (fmt === 0) blocks.unshift(read(m._stream_tag(stream)));
    m._stream_close(stream);
    const bytes = Buffer.concat(blocks);
    assert.ok(bytes.length > 500);
    if(fmt===1) assert.equal(bytes[2]>>6,1);
    const input = m._malloc(bytes.length);
    m.HEAPU8.set(bytes,input);
    const decoded = m._glint_decode_audio(input,bytes.length,info,info+4,info+8);
    assert.ok(decoded);
    const frames = m.getValue(info+8,'i32');
    assert.equal(m.getValue(info,'i32'),48000);
    assert.equal(m.getValue(info+4,'i32'),channels);
    assert.equal(frames,fmt===1 ? Math.ceil(total/1024)*1024+2048 : total);
    assert.ok(m.HEAPF32.subarray(decoded>>2,(decoded>>2)+frames*channels).some(x=>Math.abs(x)>.05));
    m._glint_free(decoded);
    m._free(input);
  }
}
m._free(info);
m._free(ptr);
console.log('Stream checks passed, AAC-LC',aac);
