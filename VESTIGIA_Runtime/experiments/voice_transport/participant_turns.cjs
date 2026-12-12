"use strict";

// Discord's speaking map supplies an application-owned turn boundary. GPT-Live
// transcript deltas are fragments and do not include a transcript-done event.
class ParticipantTurnWatcher {
  constructor({ participantId, onStart, onTurn, settleMs = 1500,
    setTimer = setTimeout, clearTimer = clearTimeout }) {
    if (typeof participantId !== "string" || !participantId ||
        typeof onStart !== "function" || typeof onTurn !== "function" ||
        !Number.isInteger(settleMs) || settleMs < 100 || settleMs > 5000 ||
        typeof setTimer !== "function" || typeof clearTimer !== "function") {
      throw new Error("invalid_participant_turn_watcher");
    }
    this.participantId = participantId;
    this.onStart = onStart;
    this.onTurn = onTurn;
    this.settleMs = settleMs;
    this.setTimer = setTimer;
    this.clearTimer = clearTimer;
    this.speaking = false;
    this.timer = null;
    this.closed = false;
    this.speakingMap = null;
    this.startListener = (userId) => this._start(userId);
    this.endListener = (userId) => this._end(userId);
  }

  attach(speakingMap) {
    if (this.closed || this.speakingMap || !speakingMap ||
        typeof speakingMap.on !== "function" || typeof speakingMap.removeListener !== "function") {
      throw new Error("invalid_speaking_map");
    }
    this.speakingMap = speakingMap;
    speakingMap.on("start", this.startListener);
    speakingMap.on("end", this.endListener);
    return this;
  }

  get hasPendingTurn() { return this.speaking || this.timer !== null; }

  _start(userId) {
    if (this.closed || userId !== this.participantId) return;
    this.speaking = true;
    if (this.timer !== null) this.clearTimer(this.timer);
    this.timer = null;
    this.onStart();
  }

  _end(userId) {
    if (this.closed || userId !== this.participantId || !this.speaking) return;
    this.speaking = false;
    if (this.timer !== null) this.clearTimer(this.timer);
    this.timer = this.setTimer(() => {
      this.timer = null;
      if (!this.closed && !this.speaking) this.onTurn();
    }, this.settleMs);
  }

  close() {
    if (this.closed) return;
    this.closed = true;
    if (this.timer !== null) this.clearTimer(this.timer);
    this.timer = null;
    this.speaking = false;
    this.speakingMap?.removeListener("start", this.startListener);
    this.speakingMap?.removeListener("end", this.endListener);
    this.speakingMap = null;
  }
}

module.exports = { ParticipantTurnWatcher };
