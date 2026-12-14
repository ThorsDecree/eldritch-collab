"use strict";

const path = require("node:path");
const fs = require("node:fs");
const { DatabaseSync } = require("node:sqlite");
const {
  ActionRowBuilder, ButtonBuilder, ButtonStyle, ChannelType, Client, Events,
  GatewayIntentBits, PermissionsBitField,
} = require("discord.js");
const { prepareCanary, runPreparedCanary } = require("./runtime_canary_operator.cjs");
const { createVoiceSessionTelemetry } = require("./voice_session_telemetry.cjs");

const POLL_MS = 250;
function fail(code) {
  const error = new Error(code);
  error.code = code;
  throw error;
}

function parseArgs(args) {
  if (args.length !== 2 || args[0] !== "--config" || !args[1]) {
    fail("usage: npm run invite-host -- --config <runtime-canary.local.json>");
  }
  return { configPath: args[1] };
}

function assertInvitationMatches(row, prepared, hostBotId) {
  const config = prepared.config;
  return row.resident_id === config.runtime.residentId &&
    row.room_id === config.runtime.roomId &&
    row.guild_id === config.discord.guildId &&
    row.invite_channel_id === config.discord.inviteChannelId &&
    row.voice_channel_id === config.discord.channelId &&
    row.participant_id === config.discord.participantId &&
    row.resident_bot_id === config.discord.residentBotId &&
    row.resident_bot_id === hostBotId && row.decision === "accept";
}

function isParticipantAlone(guild, voiceChannelId, participantId) {
  const states = guild?.voiceStates?.cache;
  if (!states || typeof states.values !== "function") return false;
  const present = [...states.values()].filter((state) => state.channelId === voiceChannelId);
  return present.length === 1 && present[0].id === participantId;
}

function isWithin(root, selected) {
  const relative = path.relative(root, selected);
  return relative === "" || (relative !== ".." && !relative.startsWith(`..${path.sep}`) &&
    !path.isAbsolute(relative));
}

function updateStatus(db, { invitationId, from, to, expiryRequired = true }) {
  const expiryClause = expiryRequired ? "AND julianday(expires_at)>julianday(?)" : "";
  const args = expiryRequired
    ? [to, new Date().toISOString(), invitationId, from, new Date().toISOString()]
    : [to, new Date().toISOString(), invitationId, from];
  const result = db.prepare(
    `UPDATE runtime_voice_invitations SET status=?, updated_at=?
     WHERE id=? AND status=? ${expiryClause}`,
  ).run(...args);
  return Number(result.changes) === 1;
}

function approveInvitation(db, invitationId, retainTranscriptAndRoomHistory) {
  if (typeof retainTranscriptAndRoomHistory !== "boolean") return false;
  const now = new Date().toISOString();
  const result = db.prepare(
    `UPDATE runtime_voice_invitations
     SET status='human_approved', human_retain_transcript_and_room_history=?, updated_at=?
     WHERE id=? AND status='awaiting_human' AND julianday(expires_at)>julianday(?)`,
  ).run(Number(retainTranscriptAndRoomHistory), now, invitationId, now);
  return Number(result.changes) === 1;
}

function makeCustomId(action, invitationId) {
  return `vestigia-voice:${action}:${invitationId}`;
}

function consentRows(invitationId, residentOptedInToRetention) {
  const buttons = residentOptedInToRetention
    ? [
        new ButtonBuilder().setCustomId(makeCustomId("accept-retain", invitationId))
          .setLabel("Allow & save transcript").setStyle(ButtonStyle.Success),
        new ButtonBuilder().setCustomId(makeCustomId("accept-no-retention", invitationId))
          .setLabel("Allow without transcript saving").setStyle(ButtonStyle.Secondary),
      ]
    : [new ButtonBuilder().setCustomId(makeCustomId("accept", invitationId))
        .setLabel("Allow voice session").setStyle(ButtonStyle.Success)];
  buttons.push(new ButtonBuilder().setCustomId(makeCustomId("decline", invitationId))
    .setLabel("Decline").setStyle(ButtonStyle.Secondary));
  return [new ActionRowBuilder().addComponents(...buttons)];
}

function stopRows(invitationId) {
  return [new ActionRowBuilder().addComponents(
    new ButtonBuilder().setCustomId(makeCustomId("stop", invitationId))
      .setLabel("Withdraw consent and stop").setStyle(ButtonStyle.Danger),
  )];
}

function consentText(prepared, row) {
  const { config, seconds, budgetCents } = prepared;
  const requestLimit = prepared.sessionGrantLimit;
  const retainTranscriptAndRoomHistory = row.retain_transcript_and_room_history === 1;
  const retentionNotice = retainTranscriptAndRoomHistory
    ? "Liora opted in to transcript/history retention. You may allow with that retention, allow the voice session without saving transcripts, or decline. If retained, participant and generated-speech transcripts become provisional/untrusted evidence in the Runtime's private room history; raw audio is not saved locally and transcripts do not prove what anyone heard. "
    : "Liora did not opt in to transcript/history retention, so no voice transcript evidence will be saved. You may allow the voice session or decline. ";
  return `<@${row.participant_id}> — Liora explicitly accepted your voice invitation. ` +
    `This is a separate, optional approval for one session of up to ${seconds} seconds. ` +
    `If you allow it, your microphone audio will be sent to OpenAI Live, and each spoken turn's ` +
    `Live transcript will be sent to the selected Runtime (${config.runtime.runtimeId} / ` +
    `${config.runtime.residentId} / ${config.runtime.roomId}) for up to ${requestLimit} Runtime request${requestLimit === 1 ? "" : "s"}. ` +
    retentionNotice +
    `The invitation and Runtime choice are ordinary text turns and may remain in normal chat history. ` +
    `OpenAI/provider-side retention may still apply; store:false does not mean Zero Data Retention. ` +
    `The exact Runtime request preview will not be shown during speech; approval covers only this bounded session. ` +
    `The estimated usage ceiling is ${budgetCents} cents, not a provider-side guarantee. ` +
    `The session stops at its time limit, after ${prepared.idleSeconds} seconds without participant speech, ` +
    `if anyone else joins or you leave, or when you withdraw consent. ` +
    `Choose Allow only if you want to start now.`;
}

async function main(args = process.argv.slice(2)) {
  let parsed, prepared;
  try {
    parsed = parseArgs(args);
    prepared = prepareCanary(parsed.configPath);
    if (!["one_request_per_session", "two_requests_per_session", "bounded_session"].includes(prepared.runtimeApprovalPolicy)) {
      fail("invitation_host_requires_bounded_session_grant");
    }
  } catch (error) {
    console.error(error?.code || "invitation_host_preflight_failed");
    process.exitCode = 2;
    return;
  }

  const dbCandidate = path.join(prepared.homePath, "memory", "continuity.db");
  let db, client;
  try {
    const dbPath = fs.realpathSync(dbCandidate);
    if (!isWithin(prepared.homePath, dbPath) || !fs.statSync(dbPath).isFile()) {
      fail("voice_invitation_database_unavailable");
    }
    db = new DatabaseSync(dbPath);
    db.exec("PRAGMA busy_timeout=3000");
    const columns = db.prepare("PRAGMA table_info(runtime_voice_invitations)").all();
    if (!columns.some((column) => column.name === "id")) fail("voice_invitation_runtime_not_ready");
    client = new Client({ intents: [GatewayIntentBits.Guilds, GatewayIntentBits.GuildVoiceStates] });
  } catch (error) {
    try { db?.close(); } catch {}
    console.error(error?.code || "voice_invitation_runtime_not_ready");
    process.exitCode = 2;
    return;
  }

  const prompts = new Map();
  let activeSession = null;
  let stopping = false;
  let pollInFlight = false;
  const stopProcess = () => {
    stopping = true;
    activeSession?.controller.abort("host_shutdown");
  };
  process.once("SIGINT", stopProcess);
  process.once("SIGTERM", stopProcess);
  if (process.platform === "win32") process.once("SIGBREAK", stopProcess);

  async function beginSession(row, prompt, interaction, retainTranscriptAndRoomHistory) {
    const guild = client.guilds.cache.get(row.guild_id);
    if (!isParticipantAlone(guild, row.voice_channel_id, row.participant_id)) {
      updateStatus(db, { invitationId: row.id, from: "awaiting_human", to: "session_failed", expiryRequired: false });
      prompts.delete(row.id);
      await interaction.update({ content: "No session started: the configured voice room no longer has exactly one participant.", components: [] });
      return;
    }
    if (!approveInvitation(db, row.id, retainTranscriptAndRoomHistory)) {
      prompts.delete(row.id);
      await interaction.update({ content: "This invitation expired or was already resolved. No session started.", components: [] });
      return;
    }

    const controller = new AbortController();
    const telemetry = createVoiceSessionTelemetry({ homePath: prepared.homePath });
    telemetry.record("consent_approved", {
      residentRetention: row.retain_transcript_and_room_history === 1,
      humanRetention: retainTranscriptAndRoomHistory,
    });
    const session = { invitationId: row.id, controller, idleTimer: null, promise: null, telemetry };
    activeSession = session;
    const resetIdle = () => {
      clearTimeout(session.idleTimer);
      session.idleTimer = setTimeout(() => {
        telemetry.record("idle_timeout");
        controller.abort("idle_timeout");
      }, prepared.idleSeconds * 1000);
      session.idleTimer.unref?.();
    };
    try {
      await interaction.update({
        content: `Consent recorded${retainTranscriptAndRoomHistory ? "; transcript/history retention is enabled" : "; transcript/history retention is off"}. Connecting to the private voice room now; use the button below to withdraw consent at any time.`,
        components: stopRows(row.id),
      });
    } catch {
      telemetry.record("host_start_failed", { stage: "consent_card_update" });
      telemetry.close();
      clearTimeout(session.idleTimer);
      activeSession = null;
      prompts.delete(row.id);
      updateStatus(db, { invitationId: row.id, from: "human_approved", to: "session_failed", expiryRequired: false });
      return;
    }
    if (!updateStatus(db, { invitationId: row.id, from: "human_approved", to: "session_started", expiryRequired: false })) {
      telemetry.record("host_start_failed", { stage: "session_state_update" });
      telemetry.close();
      controller.abort("consent_withdrawn");
      clearTimeout(session.idleTimer);
      activeSession = null;
      prompts.delete(row.id);
      await prompt.edit({ content: "The invitation could not enter the session state. No session started.", components: [] }).catch(() => {});
      return;
    }
    telemetry.record("host_session_started");

    session.promise = (async () => {
      let result = null;
      let failure = false;
      try {
        result = await runPreparedCanary(prepared, {
          discordClient: client,
          consentSignal: controller.signal,
          sessionConsent: {
            accepted: true,
            invitationId: row.id,
            guildId: row.guild_id,
            voiceChannelId: row.voice_channel_id,
            participantId: row.participant_id,
            residentId: row.resident_id,
            roomId: row.room_id,
            retainTranscriptAndRoomHistory,
          },
          onParticipantActivity: resetIdle,
          onSessionStarted: (sessionId) => {
            const bound = typeof sessionId === "string" &&
              /^[A-Za-z0-9_.:-]{1,200}$/.test(sessionId) &&
              Number(db.prepare(`UPDATE runtime_voice_invitations SET voice_session_id=?, updated_at=?
                WHERE id=? AND resident_id=? AND room_id=? AND status='session_started'
                  AND voice_session_id IS NULL`).run(
                sessionId, new Date().toISOString(), row.id,
                row.resident_id, row.room_id,
              ).changes) === 1;
            if (!bound) controller.abort("session_authority_failed");
            return bound;
          },
          onTelemetry: (event, details) => telemetry.record(event, details),
          write: (line) => process.stdout.write(`[voice-canary] ${String(line).replace(/[\r\n]+/g, " ").slice(0, 1200)}\n`),
        });
        failure = !result.finalized;
      } catch (error) {
        telemetry.record("canary_failed", {
          name: typeof error?.name === "string" ? error.name : "Error",
          code: typeof error?.code === "string" || Number.isInteger(error?.code)
            ? String(error.code) : "unclassified",
        });
        failure = true;
      } finally {
        telemetry.record("session_finished", {
          reason: result?.reason || (failure ? "canary_failed" : "completed"),
          finalized: result?.finalized === true,
          retentionEnabled: retainTranscriptAndRoomHistory,
        });
        telemetry.close();
        clearTimeout(session.idleTimer);
        updateStatus(db, {
          invitationId: row.id,
          from: "session_started",
          to: failure ? "session_failed" : "session_completed",
          expiryRequired: false,
        });
        activeSession = null;
        prompts.delete(row.id);
        const detail = result ? ` Session ended: ${result.reason}.` : " Session ended before a summary was available.";
        try {
          const retentionDetail = retainTranscriptAndRoomHistory
            ? " Transcript and provisional voice-evidence retention was enabled for the Runtime room history as separately approved."
            : " Transcript and room-history persistence were not enabled.";
          await prompt.edit({ content: `Voice session finished.${detail}${retentionDetail}`, components: [] });
        } catch {}
      }
    })();
  }

  async function onInteraction(interaction) {
    if (!interaction.isButton()) return;
    const match = interaction.customId.match(/^vestigia-voice:(accept|accept-retain|accept-no-retention|decline|stop):(vinvite_[A-Za-z0-9_-]{8,128})$/);
    if (!match) return;
    const [, action, invitationId] = match;
    const row = db.prepare("SELECT * FROM runtime_voice_invitations WHERE id=?").get(invitationId);
    const prompt = prompts.get(invitationId);
    if (!row || !prompt || interaction.message?.id !== prompt.id ||
        interaction.guildId !== row.guild_id || interaction.channelId !== row.invite_channel_id) {
      await interaction.reply({ content: "This voice invitation is unavailable.", ephemeral: true }).catch(() => {});
      return;
    }
    if (interaction.user.id !== row.participant_id) {
      await interaction.reply({ content: "Only the invited participant can approve or stop this session.", ephemeral: true });
      return;
    }
    if (action === "stop") {
      if (activeSession?.invitationId !== invitationId) {
        await interaction.reply({ content: "There is no active session for this invitation.", ephemeral: true });
        return;
      }
      await interaction.update({ content: "Consent withdrawn. Disconnecting and stopping the session.", components: [] });
      activeSession.telemetry?.record("consent_withdrawn");
      activeSession.controller.abort("consent_withdrawn");
      return;
    }
    if (row.status !== "awaiting_human") {
      await interaction.reply({ content: "This voice invitation is no longer awaiting a decision.", ephemeral: true });
      return;
    }
    if (action === "decline") {
      if (!updateStatus(db, { invitationId, from: "awaiting_human", to: "human_declined" })) {
        await interaction.update({ content: "This invitation expired. No session started.", components: [] });
        return;
      }
      prompts.delete(invitationId);
      await interaction.update({ content: "Declined. No voice connection or microphone capture was started.", components: [] });
      return;
    }
    if (action === "accept-retain" && row.retain_transcript_and_room_history !== 1) {
      await interaction.reply({ content: "Transcript retention was not enabled by the resident for this invitation.", ephemeral: true });
      return;
    }
    await beginSession(row, prompt, interaction, action === "accept-retain");
  }

  async function inviteHuman(row) {
    if (!assertInvitationMatches(row, prepared, client.user.id)) {
      updateStatus(db, { invitationId: row.id, from: "resident_accepted", to: "expired", expiryRequired: false });
      return;
    }
    const guild = client.guilds.cache.get(row.guild_id);
    if (!isParticipantAlone(guild, row.voice_channel_id, row.participant_id)) {
      updateStatus(db, { invitationId: row.id, from: "resident_accepted", to: "expired", expiryRequired: false });
      return;
    }
    const [inviteChannel, voiceChannel] = await Promise.all([
      client.channels.fetch(row.invite_channel_id),
      client.channels.fetch(row.voice_channel_id),
    ]).catch(() => [null, null]);
    const invitePermissions = inviteChannel?.permissionsFor(client.user);
    const voicePermissions = voiceChannel?.permissionsFor(client.user);
    if (!inviteChannel?.isTextBased() || inviteChannel.guild?.id !== row.guild_id ||
        !invitePermissions?.has([PermissionsBitField.Flags.ViewChannel, PermissionsBitField.Flags.SendMessages]) ||
        voiceChannel?.type !== ChannelType.GuildVoice || voiceChannel.guild?.id !== row.guild_id ||
        !voicePermissions?.has([PermissionsBitField.Flags.ViewChannel, PermissionsBitField.Flags.Connect,
          PermissionsBitField.Flags.Speak])) {
      updateStatus(db, { invitationId: row.id, from: "resident_accepted", to: "session_failed", expiryRequired: false });
      return;
    }
    if (!updateStatus(db, { invitationId: row.id, from: "resident_accepted", to: "awaiting_human" })) return;
    try {
      const prompt = await inviteChannel.send({
        content: consentText(prepared, row),
        components: consentRows(row.id, row.retain_transcript_and_room_history === 1),
        allowedMentions: { users: [row.participant_id], repliedUser: false },
      });
      prompts.set(row.id, prompt);
    } catch {
      updateStatus(db, { invitationId: row.id, from: "awaiting_human", to: "session_failed", expiryRequired: false });
    }
  }

  async function poll() {
    if (pollInFlight || stopping) return;
    pollInFlight = true;
    try {
      const now = new Date().toISOString();
      db.prepare(`UPDATE runtime_voice_invitations SET status='expired', updated_at=?
        WHERE status IN ('pending_resident','resident_accepted','awaiting_human','human_approved')
          AND resident_id=? AND room_id=? AND julianday(expires_at)<=julianday(?)`).run(
        now, prepared.config.runtime.residentId, prepared.config.runtime.roomId, now,
      );
      for (const [invitationId, prompt] of prompts) {
        const row = db.prepare("SELECT status FROM runtime_voice_invitations WHERE id=?").get(invitationId);
        if (row?.status === "expired") {
          prompts.delete(invitationId);
          await prompt.edit({ content: "This voice invitation expired. No session started.", components: [] }).catch(() => {});
        }
      }
      if (activeSession) {
        const active = db.prepare("SELECT status, decision FROM runtime_voice_invitations WHERE id=?")
          .get(activeSession.invitationId);
        if (active?.status === "session_started" && active?.decision === "resident_withdrawn") {
          activeSession.controller.abort("resident_withdrawn");
        }
        return;
      }
      const row = db.prepare(`SELECT * FROM runtime_voice_invitations
        WHERE status='resident_accepted' AND decision='accept' AND resident_id=? AND room_id=?
        ORDER BY created_at LIMIT 1`).get(prepared.config.runtime.residentId, prepared.config.runtime.roomId);
      if (row) await inviteHuman(row);
    } catch {
      process.stderr.write("[voice-invitation-host] poll_failed\n");
    } finally {
      pollInFlight = false;
    }
  }

  try {
    client.on(Events.InteractionCreate, (interaction) => { void onInteraction(interaction).catch(() => {}); });
    client.on(Events.Error, () => process.stderr.write("[voice-invitation-host] discord_gateway_error\n"));
    await client.login(prepared.discordToken);
    if (!client.user || client.user.id !== prepared.config.discord.residentBotId) {
      fail("voice_host_identity_mismatch");
    }
    await client.guilds.fetch(prepared.config.discord.guildId);
    process.stdout.write("[voice-invitation-host] ready\n");
    while (!stopping) {
      await poll();
      await new Promise((resolve) => setTimeout(resolve, POLL_MS));
    }
    if (activeSession?.promise) await activeSession.promise;
  } catch {
    process.stderr.write("[voice-invitation-host] stopped_after_error\n");
    process.exitCode = 1;
  } finally {
    try { client.destroy(); } catch {}
    try { db.close(); } catch {}
    process.removeListener("SIGINT", stopProcess);
    process.removeListener("SIGTERM", stopProcess);
    if (process.platform === "win32") process.removeListener("SIGBREAK", stopProcess);
  }
}

if (require.main === module) void main();
module.exports = { main, parseArgs, assertInvitationMatches, isParticipantAlone, isWithin, updateStatus, approveInvitation };
