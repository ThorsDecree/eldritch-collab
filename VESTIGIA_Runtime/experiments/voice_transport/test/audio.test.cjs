"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const { Stereo48ToMono24, Mono24ToStereo48 } = require("../audio.cjs");

test("downmixing and decimation preserve channel values across packet boundaries", () => {
  const pcm = Buffer.alloc(4 * 5);
  [1000, 2000, 3000, 4000, 5000].forEach((x, i) => {
    pcm.writeInt16LE(x, i * 4); pcm.writeInt16LE(x, i * 4 + 2);
  });
  const whole = new Stereo48ToMono24().convert(pcm);
  const split = new Stereo48ToMono24();
  assert.deepEqual(Buffer.concat([split.convert(pcm.subarray(0, 4)), split.convert(pcm.subarray(4))]), whole);
  assert.equal(whole.readInt16LE(0), 1500);
  assert.equal(whole.readInt16LE(2), 3500);
  assert.throws(() => new Stereo48ToMono24().convert(Buffer.alloc(3)));
});

test("upsampling preserves odd-byte boundaries and outputs identical stereo channels", () => {
  const pcm = Buffer.alloc(8);
  [1000, 2000, 3000, 4000].forEach((x, i) => pcm.writeInt16LE(x, i * 2));
  const whole = new Mono24ToStereo48().convert(pcm);
  const split = new Mono24ToStereo48();
  assert.deepEqual(Buffer.concat([split.convert(pcm.subarray(0, 3)), split.convert(pcm.subarray(3))]), whole);
  assert.equal(whole.length, 24);
  for (let i = 0; i < whole.length; i += 4) assert.equal(whole.readInt16LE(i), whole.readInt16LE(i + 2));
  assert.equal(whole.readInt16LE(0), 1000);
  assert.equal(whole.readInt16LE(4), 1500);
});
