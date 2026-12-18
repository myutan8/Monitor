// Newline-framed protocol reader for the DSH desktop bridge.
// Keeps incomplete frames across chunks and consumes every complete line so two
// frames arriving in one TCP chunk (or nonce + request together) are not merged.

export const MAX_BRIDGE_BUFFER_BYTES = 4 * 1024 * 1024;
export const MAX_BRIDGE_FRAME_BYTES = 2 * 1024 * 1024;

export class BridgeLineReader {
  constructor(maxBuffer = MAX_BRIDGE_BUFFER_BYTES, maxFrame = MAX_BRIDGE_FRAME_BYTES) {
    this.maxBuffer = maxBuffer;
    this.maxFrame = maxFrame;
    this.buffer = Buffer.alloc(0);
    this.failed = false;
  }

  push(chunk) {
    if (this.failed) return [];
    const data = Buffer.isBuffer(chunk) ? chunk : Buffer.from(chunk);
    if (this.buffer.length + data.length > this.maxBuffer) {
      this.failed = true;
      this.buffer = Buffer.alloc(0);
      return [];
    }
    this.buffer = this.buffer.length ? Buffer.concat([this.buffer, data]) : data;
    const lines = [];
    for (;;) {
      const nl = this.buffer.indexOf(0x0a);
      if (nl < 0) break;
      if (nl > this.maxFrame) {
        this.failed = true;
        this.buffer = Buffer.alloc(0);
        return [];
      }
      let line = this.buffer.subarray(0, nl);
      if (line.length && line[line.length - 1] === 0x0d) line = line.subarray(0, line.length - 1);
      this.buffer = this.buffer.subarray(nl + 1);
      lines.push(line);
    }
    if (this.buffer.length > this.maxFrame) {
      this.failed = true;
      this.buffer = Buffer.alloc(0);
      return [];
    }
    return lines;
  }
}
