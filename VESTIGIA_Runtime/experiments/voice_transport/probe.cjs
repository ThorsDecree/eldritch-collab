"use strict";

const { Readable } = require("node:stream");
const { Client, GatewayIntentBits, ChannelType, Events } = require("discord.js");
const voice = require("@discordjs/voice");
const OpusScript = require("opusscript");
const { parseArgs, participantsAreAllowed, enforceParticipants, makeGuard, makeTestTone, hasSignal } = require("./policy.cjs");

class Stopped extends Error {}

function whileActive(promise, guard) {
  return Promise.race([
    promise,
    guard.stopped.then((reason) => { throw new Stopped(reason); }),
  ]);
}

async function runProbe(options, token, dependencies = {}) {
  const DiscordClient = dependencies.Client || Client;
  const transport = dependencies.voice || voice;
  const Decoder = dependencies.OpusScript || OpusScript;
  const channelTypes = dependencies.ChannelType || ChannelType;
  const log = dependencies.log || console.log;
  const client = new DiscordClient({ intents: [GatewayIntentBits.Guilds, GatewayIntentBits.GuildVoiceStates] });
  let guild, connection, stream, decoder, player;
  let packets = 0, packetsWithSignal = 0;
  let wasReady = false;
  const guard = makeGuard(options.seconds, () => {
    try { stream?.destroy(); } catch {}
    try { decoder?.delete(); } catch {}
    try { player?.stop(true); } catch {}
    try { connection?.destroy(); } catch {}
    try { client.destroy(); } catch {}
  });
  const stopBySignal = () => guard.stop("operator_cancelled");
  process.once("SIGINT", stopBySignal);
  process.once("SIGTERM", stopBySignal);
  client.on("error", () => guard.stop("discord_gateway_error"));
  client.on("shardDisconnect", () => guard.stop("discord_gateway_disconnected"));
  client.on("voiceStateUpdate", (oldState, newState) => {
    if (guild && client.user && guard.active) {
      // React to the event itself even if a cache update is delayed.
      if (newState?.channelId === options.channel && newState.id !== options.participant &&
        newState.id !== client.user.id) return guard.stop("membership_changed");
      if (oldState?.channelId === options.channel && newState?.channelId !== options.channel &&
        (oldState.id === options.participant || (wasReady && oldState.id === client.user.id))) {
        return guard.stop("membership_changed");
      }
      enforceParticipants(guild.voiceStates.cache.values(), options.channel,
        options.participant, client.user.id, guard, wasReady);
    }
  });

  try {
    // login() can resolve before all guild voice states are ready to inspect.
    const ready = new Promise((resolve) => {
      if (client.isReady()) resolve();
      else client.once(Events.ClientReady, resolve);
    });
    const login = client.login(token);
    // If the deadline wins while login is in flight, close any late connection too.
    login.then(() => { if (!guard.active) client.destroy(); }, () => {});
    await whileActive(login, guard);
    await whileActive(ready, guard);
    if (!client.user || client.user.id === options.participant) throw new Error("invalid_test_bot");
    guild = await whileActive(client.guilds.fetch(options.guild), guard);
    const channel = await whileActive(guild.channels.fetch(options.channel), guard);
    if (!channel || channel.type !== channelTypes.GuildVoice) throw new Error("invalid_voice_channel");
    if ([...guild.voiceStates.cache.values()].some((state) => state.id === client.user.id && state.channelId)) {
      throw new Error("bot_already_in_voice");
    }
    if (!participantsAreAllowed(guild.voiceStates.cache.values(), options.channel,
      options.participant, client.user.id)) throw new Error("participant_not_alone");

    connection = transport.joinVoiceChannel({
      guildId: options.guild,
      channelId: options.channel,
      adapterCreator: guild.voiceAdapterCreator,
      selfDeaf: options.mode !== "receive",
      selfMute: options.mode !== "send",
    });
    connection.on("error", () => guard.stop("voice_connection_error"));
    connection.on("stateChange", (_old, next) => {
      if (guard.active && (next.status === transport.VoiceConnectionStatus.Disconnected ||
        next.status === transport.VoiceConnectionStatus.Destroyed)) {
        guard.stop("voice_connection_lost");
      }
    });
    await whileActive(transport.entersState(connection, transport.VoiceConnectionStatus.Ready, 15000), guard);
    if (!enforceParticipants(guild.voiceStates.cache.values(), options.channel,
      options.participant, client.user.id, guard, true)) throw new Stopped(guard.reason);
    wasReady = true;

    if (options.mode === "receive") {
      decoder = new Decoder(48000, 2, Decoder.Application.AUDIO);
      stream = connection.receiver.subscribe(options.participant, { end: { behavior: transport.EndBehaviorType.Manual } });
      stream.on("error", () => guard.stop("receive_error"));
      stream.on("data", (packet) => {
        if (!guard.active || !enforceParticipants(guild.voiceStates.cache.values(), options.channel,
          options.participant, client.user.id, guard, true)) return;
        try {
          const pcm = decoder.decode(packet);
          packets++;
          if (hasSignal(pcm)) packetsWithSignal++;
        } catch { guard.stop("decode_error"); }
      });
      log("Receive probe active. Speak if you wish; no audio is saved or transcribed.");
      await guard.stopped;
    } else {
      player = transport.createAudioPlayer();
      player.on("error", () => guard.stop("playback_error"));
      connection.subscribe(player);
      const resource = transport.createAudioResource(Readable.from([makeTestTone()]), { inputType: transport.StreamType.Raw });
      player.play(resource);
      await whileActive(transport.entersState(player, transport.AudioPlayerStatus.Playing, 10000), guard);
      await whileActive(transport.entersState(player, transport.AudioPlayerStatus.Idle, 10000), guard);
      guard.stop("playback_complete");
    }
  } catch (error) {
    if (!(error instanceof Stopped)) {
      const known = new Set(["invalid_test_bot", "invalid_voice_channel", "bot_already_in_voice", "participant_not_alone"]);
      guard.stop(known.has(error.message) ? error.message : "setup_or_transport_error");
    }
  } finally {
    guard.stop("finished");
    process.removeListener("SIGINT", stopBySignal);
    process.removeListener("SIGTERM", stopBySignal);
  }
  return { reason: guard.reason, wasReady, packets, packetsWithSignal };
}

async function main() {
  let options;
  try { options = parseArgs(process.argv.slice(2)); }
  catch (error) { console.error(`Invalid arguments: ${error.message}`); process.exitCode = 2; return; }
  const token = process.env.VOICE_TEST_TOKEN;
  if (!token) { console.error("Set VOICE_TEST_TOKEN to the dedicated test bot token."); process.exitCode = 2; return; }
  const result = await runProbe(options, token);
  console.log(`Probe ended: ${result.reason}; voice_ready=${result.wasReady}; decoded_packets=${result.packets}; packets_with_signal=${result.packetsWithSignal}`);
  if (!result.wasReady || !["duration_limit", "playback_complete", "operator_cancelled"].includes(result.reason)) process.exitCode = 1;
}

if (require.main === module) main().catch(() => { console.error("Probe failed."); process.exitCode = 1; });
module.exports = { runProbe, whileActive };
