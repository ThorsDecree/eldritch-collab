"use strict";

// Deliberately small test converters. They preserve stream boundaries, but use
// simple interpolation/averaging rather than a production-quality resampler.
class Stereo48ToMono24 {
  constructor() { this.pending = null; }
  convert(input) {
    if (input.length % 4) throw new Error("invalid_stereo_frame");
    const values = [];
    for (let i = 0; i < input.length; i += 4) {
      const mono = Math.round((input.readInt16LE(i) + input.readInt16LE(i + 2)) / 2);
      if (this.pending === null) this.pending = mono;
      else { values.push(Math.round((this.pending + mono) / 2)); this.pending = null; }
    }
    const out = Buffer.alloc(values.length * 2);
    values.forEach((value, i) => out.writeInt16LE(value, i * 2));
    return out;
  }
}

class Mono24ToStereo48 {
  constructor() { this.pendingByte = null; this.previous = null; }
  convert(input) {
    const joined = this.pendingByte === null ? input : Buffer.concat([Buffer.from([this.pendingByte]), input]);
    const complete = joined.length - (joined.length % 2);
    this.pendingByte = complete === joined.length ? null : joined[complete];
    const frames = [];
    for (let i = 0; i < complete; i += 2) {
      const sample = joined.readInt16LE(i);
      if (this.previous !== null) {
        frames.push(this.previous, Math.round((this.previous + sample) / 2));
      }
      this.previous = sample;
    }
    const out = Buffer.alloc(frames.length * 4);
    frames.forEach((sample, i) => {
      out.writeInt16LE(sample, i * 4);
      out.writeInt16LE(sample, i * 4 + 2);
    });
    return out;
  }
}

module.exports = { Stereo48ToMono24, Mono24ToStereo48 };
