const fs = require("fs");
const path = require("path");

const CSV_PATH = path.join(__dirname, "games backlog - Лист1.csv");
const UA =
  "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36";
const DELAY_MS = 1500;

async function getToken() {
  const res = await fetch(
    `https://howlongtobeat.com/api/find/init?t=${Date.now()}`,
    {
      headers: { "User-Agent": UA, Referer: "https://howlongtobeat.com/" },
    },
  );
  if (!res.ok) throw new Error(`Init failed: ${res.status}`);
  return res.json();
}

async function searchGame(name, auth) {
  const body = {
    searchType: "games",
    searchTerms: name.trim().split(" "),
    searchPage: 1,
    size: 5,
    searchOptions: {
      games: {
        userId: 0,
        platform: "",
        sortCategory: "popular",
        rangeCategory: "main",
        rangeTime: { min: 0, max: 0 },
        gameplay: { perspective: "", flow: "", genre: "", difficulty: "" },
        rangeYear: { min: "", max: "" },
        modifier: "",
      },
      users: { sortCategory: "postcount" },
      lists: { sortCategory: "" },
      filter: "",
      sort: 0,
      randomizer: 0,
    },
    useCache: true,
    [auth.hpKey]: auth.hpVal,
  };

  const res = await fetch("https://howlongtobeat.com/api/find", {
    method: "POST",
    headers: {
      "User-Agent": UA,
      Referer: "https://howlongtobeat.com/",
      "Content-Type": "application/json",
      "x-auth-token": auth.token,
      "x-hp-key": auth.hpKey,
      "x-hp-val": auth.hpVal,
    },
    body: JSON.stringify(body),
  });

  if (!res.ok) throw new Error(`Search failed: ${res.status}`);
  return res.json();
}

function formatTime(seconds) {
  if (!seconds || seconds <= 0) return "";
  const hours = seconds / 3600;
  return Math.round(hours * 2) / 2;
}

function parseCsv(text) {
  const lines = text.replace(/\r/g, "").trim().split("\n");
  const header = lines[0];
  const rows = lines.slice(1).map((line) => {
    const parts = line.split(",");
    return {
      title: parts[0] || "",
      time: (parts[1] || "").trim(),
      hype: parts[2] || "",
      started: parts[3] || "",
      extra: parts.slice(4).join(","),
    };
  });
  return { header, rows };
}

function toCsv(header, rows) {
  const lines = [header];
  for (const r of rows) {
    const base = [r.title, r.time, r.hype, r.started];
    if (r.extra) base.push(r.extra);
    lines.push(base.join(","));
  }
  return lines.join("\n");
}

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

async function main() {
  const csv = fs.readFileSync(CSV_PATH, "utf-8");
  const { header, rows } = parseCsv(csv);

  const toUpdate = rows.filter((r) => !r.time);
  console.log(
    `Found ${rows.length} games, ${toUpdate.length} need time data.\n`,
  );

  if (toUpdate.length === 0) {
    console.log("All games already have completion times!");
    return;
  }

  let auth = await getToken();
  console.log("Got auth token.\n");

  let refreshCount = 0;

  for (let i = 0; i < toUpdate.length; i++) {
    const row = toUpdate[i];
    const title = row.title.replace(/™/g, "").replace(/[®©]/g, "").trim();

    process.stdout.write(`[${i + 1}/${toUpdate.length}] "${row.title}" ... `);

    try {
      let result = await searchGame(title, auth);

      // Refresh token on 403
      if (result.error || (!result.data && refreshCount < 3)) {
        auth = await getToken();
        refreshCount++;
        result = await searchGame(title, auth);
      }

      if (result.data && result.data.length > 0) {
        const game = result.data[0];
        const mainTime = game.comp_main;
        const formatted = formatTime(mainTime);
        row.time = formatted;
        console.log(
          `${game.game_name} -> ${formatted || "no data"} (main story)`,
        );
      } else {
        console.log("not found");
      }
    } catch (err) {
      if (err.message.includes("403")) {
        auth = await getToken();
        refreshCount++;
        i--; // retry this game
        console.log("token expired, refreshing...");
      } else {
        console.log(`error: ${err.message}`);
      }
    }

    if (i < toUpdate.length - 1) await sleep(DELAY_MS);
  }

  const output = toCsv(header, rows);
  fs.writeFileSync(CSV_PATH, output, "utf-8");
  console.log(`\nDone! Updated CSV saved.`);
}

main().catch(console.error);
