"use strict";

// The binaries and their digests come from the official Astral uv release.
const version = "0.11.3";
const digests = {
    "aarch64-apple-darwin": "2bc3d0c7bf2bd08325b1e170abac6f7e5b3346e1d4eab3370d17cefec934996f",
    "x86_64-apple-darwin": "b0e05e0b43a000fdc2132ee3f3400ba5dee427bc2337d3ec4eb8cf4f3d5722af",
    "aarch64-unknown-linux-gnu": "711382e3158433f06b11d99afb440f4416359fc3c84558886d8ed8826a921bff",
    "aarch64-unknown-linux-musl": "8ecec82cb9a744d5fabff6d16d7777218a7730f699d2aa0d2f751c17858e2efa",
    "x86_64-unknown-linux-gnu": "c0f3236f146e55472663cfbcc9be3042a9f1092275bbe3fe2a56a6cbfd3da5ce",
    "x86_64-unknown-linux-musl": "8b40cf16b849634b81a530a3d0a0bcae5f24996ef9ae782976fd69b6266d3b8e",
    "i686-unknown-linux-gnu": "b9410c8dae2fa0d4939af5b0ee7272d5591bd55890e8274dcf7f1aea84bfe043",
    "i686-unknown-linux-musl": "afe533fd409105e753d844490c65a4375e75bfb3812e49122684f996bed9e90a",
    "armv7-unknown-linux-gnueabihf": "13c9a0f5f624275ccd36db2896607f4fee3585f420734b16f6c66d70e32aa458",
    "armv7-unknown-linux-musleabihf": "260a88e2f00daab0363a745fde036a7881002d7a81094388f31925acb284110b",
    "arm-unknown-linux-musleabihf": "3d021046a94ad11f12b9d83f36442a1a28e92e7149c3f79ba2951c96653dafac",
    "powerpc64le-unknown-linux-gnu": "5cdcadf4d50a5354312bc8ef37c2a6cfab4e2f13ccdf8380d3012b927b4ded95",
    "riscv64gc-unknown-linux-gnu": "8271e07ed9695870f4b0ae5ec722e3ae08fff280068f08bc6a8ca76c67d7fefa",
    "riscv64gc-unknown-linux-musl": "b750fc8393ced9939448849b05e94de6bf1e998bb7030c4ebe744b47b372bce9",
    "s390x-unknown-linux-gnu": "6dc4f555a5f6515f7fddb281422d2a8a3943853dae5de837bbb5d996d7576c71",
};

const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const https = require("node:https");
const crypto = require("node:crypto");
const { spawnSync } = require("node:child_process");
const { pipeline } = require("node:stream/promises");

function candidates(platform, arch, glibc, armVersion, endian) {
    const cpu = {
        x64: "x86_64", arm64: "aarch64", ia32: "i686", arm: armVersion >= 7 ? "armv7" : "arm",
        ppc64: endian === "LE" ? "powerpc64le" : undefined, riscv64: "riscv64gc", s390x: "s390x",
    }[arch];
    if (!cpu) return [];
    if (platform === "darwin") return [cpu + "-apple-darwin"].filter(target => digests[target]);
    if (platform !== "linux") return [];
    const abi = arch === "arm" ? "eabihf" : "";
    return (glibc ? ["gnu", "musl"] : ["musl", "gnu"])
        .map(libc => cpu + "-unknown-linux-" + libc + abi).filter(target => digests[target]);
}

function working(executable) {
    const result = spawnSync(executable, ["--version"], { encoding: "utf8", timeout: 10000 });
    return result.status === 0 && result.stdout.trim().split(/\s+/)[1] === version;
}

function response(url, redirects = 8) {
    return new Promise((resolve, reject) => {
        if (new URL(url).protocol !== "https:" || redirects < 0) {
            reject(new Error("Invalid uv download redirect"));
            return;
        }
        const request = https.get(url, incoming => {
            if (incoming.statusCode >= 300 && incoming.statusCode < 400 && incoming.headers.location) {
                incoming.resume();
                resolve(response(new URL(incoming.headers.location, url).href, redirects - 1));
            } else if (incoming.statusCode === 200) {
                resolve(incoming);
            } else {
                incoming.resume();
                reject(new Error("uv download returned HTTP " + incoming.statusCode));
            }
        });
        request.setTimeout(30000, () => request.destroy(new Error("uv download timed out")));
        request.on("error", reject);
    });
}

async function download(url, filename) {
    // curl honours machine proxy and trust configuration. Node is the fallback on minimal npm hosts.
    const curl = spawnSync("curl", ["-fsSL", "--retry", "2", "--connect-timeout", "15",
        "--max-time", "180", "-o", filename, url], { stdio: "ignore", timeout: 200000 });
    if (curl.status === 0) return;
    fs.rmSync(filename, { force: true });
    await pipeline(await response(url), fs.createWriteStream(filename, { flags: "wx", mode: 0o600 }));
}

async function checksum(filename) {
    const hash = crypto.createHash("sha256");
    for await (const chunk of fs.createReadStream(filename)) hash.update(chunk);
    return hash.digest("hex");
}

async function install(target, directory) {
    const uv = path.join(directory, "uv");
    if (working(uv)) return uv;
    fs.mkdirSync(directory, { recursive: true });
    const temporary = fs.mkdtempSync(path.join(directory, ".install-"));
    try {
        const release = "uv-" + target;
        const archive = path.join(temporary, release + ".tar.gz");
        console.error("Freehand is installing uv " + version + " for " + target + "...");
        await download("https://github.com/astral-sh/uv/releases/download/" + version + "/" +
            release + ".tar.gz", archive);
        if (await checksum(archive) !== digests[target]) throw new Error("uv archive checksum mismatch");
        const tar = require("tar");
        await tar.x({ file: archive, cwd: temporary, strip: 1, strict: true,
            filter: name => name === release + "/uv" || name === release + "/uvx" });
        const staged = path.join(temporary, "uv");
        fs.chmodSync(staged, 0o755);
        if (!working(staged)) throw new Error("uv binary cannot run on this machine");
        const uvx = path.join(temporary, "uvx");
        if (fs.existsSync(uvx)) {
            fs.chmodSync(uvx, 0o755);
            fs.renameSync(uvx, path.join(directory, "uvx"));
        }
        // Atomic replacement also permits simultaneous first launches without a partial executable.
        fs.renameSync(staged, uv);
        return uv;
    } finally {
        fs.rmSync(temporary, { recursive: true, force: true });
    }
}

async function main() {
    const glibc = process.platform === "linux" && process.report.getReport().header.glibcVersionRuntime;
    const targets = candidates(process.platform, process.arch, glibc, process.config.variables.arm_version,
        os.endianness());
    if (!targets.length) {
        throw new Error("No official uv build is available for " + process.platform + "/" + process.arch);
    }
    const root = path.join(process.env.XDG_DATA_HOME || path.join(os.homedir(), ".local", "share"),
        "freehand", "uv", version);
    const failures = [];
    for (const target of targets) {
        try {
            console.log(await install(target, path.join(root, target)));
            return;
        } catch (error) {
            failures.push(target + ": " + error.message);
        }
    }
    throw new Error(failures.join("; "));
}

if (require.main === module) {
    main().catch(error => {
        console.error("Freehand could not automatically install uv: " + error.message);
        process.exitCode = 1;
    });
}

module.exports = { candidates };
