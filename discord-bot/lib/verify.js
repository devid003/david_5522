// Checks that a request really comes from Discord (Ed25519 signature).
import crypto from "node:crypto";

const PREFIX = Buffer.from("302a300506032b6570032100", "hex");

export function verifyDiscord(raw, signature, timestamp) {
  try {
    const key = crypto.createPublicKey({
      key: Buffer.concat([PREFIX, Buffer.from(process.env.DISCORD_PUBLIC_KEY || "", "hex")]),
      format: "der", type: "spki",
    });
    return crypto.verify(null, Buffer.from(timestamp + raw), key, Buffer.from(signature || "", "hex"));
  } catch {
    return false;
  }
}
