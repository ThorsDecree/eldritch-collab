"use strict";

const { createHash } = require("node:crypto");

const PROFILE_KEYS = [
  "schemaVersion", "profileId", "residentId", "revision", "displayName",
  "voiceDescription", "scriptHint", "auditionPassage", "promptAuthoring",
  "authorship", "providerBindings",
];
const AUTHORSHIP_KEYS = ["state", "authorId", "authoredAt"];
const PROMPT_AUTHORING_KEYS = ["mode", "controls"];
const ASSEMBLY_CONTROL_KEYS = [
  "accent", "age", "presentation", "timbre", "texture", "pitch",
  "loudness", "speechRate", "distinctiveness", "personality",
];
const TEXT_CONTROL_KEYS = ["accent", "age", "presentation", "timbre", "texture"];
const SLIDER_CONTROL_KEYS = ["pitch", "loudness", "speechRate", "distinctiveness"];
const BINDING_KEYS = [
  "bindingId", "provider", "apiFamily", "sessionModel", "voiceId",
  "profileRevision", "profileSha256", "status", "boundAt",
];
const APPROVAL_KEYS = [
  "scope", "profileId", "residentId", "revision", "profileSha256", "requestSha256",
  "approvedByResidentId", "approvedAt",
];
const CREATE_SCOPE = "openai.prompt_voice.create";
const PROMPT_MODELS = new Set(["auto", "2026-10-08"]);

function fail(code) {
  const error = new Error(code);
  error.code = code;
  throw error;
}

function record(value) {
  return value !== null && typeof value === "object" && !Array.isArray(value);
}

function exactKeys(value, expected, code) {
  if (!record(value)) fail(code);
  const actual = Object.keys(value).sort();
  const wanted = [...expected].sort();
  if (actual.length !== wanted.length || actual.some((key, index) => key !== wanted[index])) {
    fail(code);
  }
}

function nonblank(value, maxLength, code) {
  if (typeof value !== "string" || !value.trim() || value.length > maxLength) fail(code);
}

function isDateTime(value) {
  return typeof value === "string" && Number.isFinite(Date.parse(value)) &&
    /T/.test(value) && /(?:Z|[+-]\d{2}:\d{2})$/.test(value);
}

function validatePromptAuthoring(value, authorshipState) {
  if (value === null) {
    if (authorshipState !== "awaiting_resident") fail("missing_voice_prompt_authoring");
    return;
  }
  exactKeys(value, PROMPT_AUTHORING_KEYS, "invalid_voice_prompt_authoring");
  if (!["assembled", "written"].includes(value.mode)) {
    fail("invalid_voice_prompt_authoring_mode");
  }
  if (value.mode === "written") {
    if (value.controls !== null) fail("unexpected_assembled_voice_controls");
    return;
  }

  exactKeys(value.controls, ASSEMBLY_CONTROL_KEYS, "invalid_voice_prompt_controls");
  for (const key of TEXT_CONTROL_KEYS) {
    const item = value.controls[key];
    if (item !== null) nonblank(item, 128, "invalid_voice_prompt_control");
  }
  if (value.controls.personality !== null &&
      (typeof value.controls.personality !== "string" ||
       value.controls.personality.length > 2000)) {
    fail("invalid_voice_prompt_personality");
  }
  for (const key of SLIDER_CONTROL_KEYS) {
    const item = value.controls[key];
    if (item !== null && (!Number.isSafeInteger(item) || item < 0 || item > 100)) {
      fail("invalid_voice_prompt_slider");
    }
  }
}

function validateVoiceProfile(profile) {
  exactKeys(profile, PROFILE_KEYS, "invalid_voice_profile_shape");
  if (profile.schemaVersion !== 1) fail("unsupported_voice_profile_schema");
  nonblank(profile.profileId, 128, "invalid_voice_profile_id");
  nonblank(profile.residentId, 128, "invalid_voice_profile_resident");
  if (!Number.isSafeInteger(profile.revision) || profile.revision < 1) {
    fail("invalid_voice_profile_revision");
  }
  nonblank(profile.displayName, 256, "invalid_voice_profile_display_name");
  if (typeof profile.voiceDescription !== "string" || profile.voiceDescription.length > 2000) {
    fail("invalid_voice_description");
  }
  if (profile.scriptHint !== null) {
    nonblank(profile.scriptHint, 2000, "invalid_voice_script_hint");
  }
  if (profile.auditionPassage !== null &&
      (typeof profile.auditionPassage !== "string" || profile.auditionPassage.length > 2000)) {
    fail("invalid_voice_audition_passage");
  }
  exactKeys(profile.authorship, AUTHORSHIP_KEYS, "invalid_voice_profile_authorship");
  if (!["awaiting_resident", "resident_authored", "coauthored"].includes(profile.authorship.state)) {
    fail("invalid_voice_profile_authorship_state");
  }
  if (profile.authorship.state === "awaiting_resident") {
    if (profile.authorship.authorId !== null || profile.authorship.authoredAt !== null) {
      fail("unearned_voice_profile_authorship");
    }
  } else {
    nonblank(profile.authorship.authorId, 128, "invalid_voice_profile_author");
    if (!isDateTime(profile.authorship.authoredAt)) fail("invalid_voice_profile_authored_at");
    if (profile.authorship.state === "resident_authored" &&
        profile.authorship.authorId !== profile.residentId) {
      fail("resident_authorship_mismatch");
    }
  }
  validatePromptAuthoring(profile.promptAuthoring, profile.authorship.state);
  if (!Array.isArray(profile.providerBindings) || profile.providerBindings.length > 16) {
    fail("invalid_voice_profile_bindings");
  }
  const bindingIds = new Set();
  for (const binding of profile.providerBindings) {
    exactKeys(binding, BINDING_KEYS, "invalid_voice_profile_binding");
    nonblank(binding.bindingId, 128, "invalid_voice_profile_binding_id");
    nonblank(binding.provider, 64, "invalid_voice_profile_provider");
    nonblank(binding.apiFamily, 64, "invalid_voice_profile_api_family");
    nonblank(binding.sessionModel, 128, "invalid_voice_profile_model");
    nonblank(binding.voiceId, 256, "invalid_voice_profile_voice_id");
    if (!Number.isSafeInteger(binding.profileRevision) || binding.profileRevision < 1 ||
        binding.profileRevision > profile.revision) {
      fail("invalid_voice_profile_binding_revision");
    }
    if (!/^[a-f0-9]{64}$/.test(binding.profileSha256)) {
      fail("invalid_voice_profile_binding_digest");
    }
    if (!["active", "disabled", "revoked"].includes(binding.status)) {
      fail("invalid_voice_profile_binding_status");
    }
    if (!isDateTime(binding.boundAt)) fail("invalid_voice_profile_binding_time");
    if (bindingIds.has(binding.bindingId)) fail("duplicate_voice_profile_binding_id");
    bindingIds.add(binding.bindingId);
  }
  return profile;
}

function profileDigest(profile) {
  validateVoiceProfile(profile);
  const canonical = JSON.stringify({
    schemaVersion: profile.schemaVersion,
    profileId: profile.profileId,
    residentId: profile.residentId,
    revision: profile.revision,
    displayName: profile.displayName,
    voiceDescription: profile.voiceDescription,
    scriptHint: profile.scriptHint,
    auditionPassage: profile.auditionPassage,
    promptAuthoring: profile.promptAuthoring === null ? null : {
      mode: profile.promptAuthoring.mode,
      controls: profile.promptAuthoring.controls === null ? null :
        Object.fromEntries(ASSEMBLY_CONTROL_KEYS.map((key) =>
          [key, profile.promptAuthoring.controls[key]])),
    },
    authorship: {
      state: profile.authorship.state,
      authorId: profile.authorship.authorId,
      authoredAt: profile.authorship.authoredAt,
    },
  });
  return createHash("sha256").update(canonical, "utf8").digest("hex");
}

function assertAuthoredPrompt(profile) {
  if (profile.authorship.state === "awaiting_resident") fail("voice_prompt_not_resident_authored");
  if (!profile.voiceDescription.trim()) fail("empty_voice_description");
}

function previewPromptVoiceCreation(profile, options = {}) {
  validateVoiceProfile(profile);
  assertAuthoredPrompt(profile);
  const model = options.model ?? "auto";
  if (!PROMPT_MODELS.has(model)) fail("unsupported_prompt_voice_creation_model");
  const request = {
    type: "prompt",
    name: profile.displayName,
    prompt: profile.voiceDescription,
    model,
  };
  if (profile.scriptHint !== null) request.script_hint = profile.scriptHint;
  const profileSha256 = profileDigest(profile);
  const requestSha256 = createHash("sha256").update(JSON.stringify({
    scope: CREATE_SCOPE,
    profileSha256,
    method: "POST",
    endpoint: "/v1/audio/voices",
    request,
  }), "utf8").digest("hex");
  return {
    method: "POST",
    endpoint: "/v1/audio/voices",
    request,
    profileSha256,
    requestSha256,
    networkRequested: false,
  };
}

function buildPromptVoiceCreationRequest(profile, approval, options = {}) {
  const preview = previewPromptVoiceCreation(profile, options);
  exactKeys(approval, APPROVAL_KEYS, "invalid_voice_creation_approval");
  if (approval.scope !== CREATE_SCOPE ||
      approval.profileId !== profile.profileId ||
      approval.residentId !== profile.residentId ||
      approval.revision !== profile.revision ||
      approval.profileSha256 !== preview.profileSha256 ||
      approval.requestSha256 !== preview.requestSha256 ||
      approval.approvedByResidentId !== profile.residentId ||
      !isDateTime(approval.approvedAt)) {
    fail("voice_creation_approval_mismatch");
  }
  return structuredClone(preview.request);
}

function buildLiveVoiceSessionSettings(profile, bindingId, conversationInstructions) {
  validateVoiceProfile(profile);
  assertAuthoredPrompt(profile);
  nonblank(bindingId, 128, "invalid_voice_profile_binding_id");
  nonblank(conversationInstructions, 12000, "invalid_live_instructions");

  const binding = profile.providerBindings.find((item) => item.bindingId === bindingId);
  if (!binding || binding.status !== "active" ||
      binding.profileRevision !== profile.revision ||
      binding.profileSha256 !== profileDigest(profile) ||
      binding.provider !== "openai" || binding.apiFamily !== "gpt-live") {
    fail("voice_profile_binding_unavailable");
  }
  return {
    model: binding.sessionModel,
    instructions: conversationInstructions.trim() + "\n\nVoice description:\n" + profile.voiceDescription,
    audio: { output: { voice: { id: binding.voiceId } } },
  };
}

module.exports = {
  CREATE_SCOPE,
  buildLiveVoiceSessionSettings,
  buildPromptVoiceCreationRequest,
  previewPromptVoiceCreation,
  profileDigest,
  validateVoiceProfile,
};
