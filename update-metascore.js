const fs = require("fs");
const path = require("path");

const CSV_PATH = path.join(__dirname, "games backlog - Лист1.csv");
const UA =
  "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36";
const DELAY_MS = 1500;

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

async function getMetascore(gameName) {
  const query = gameName
    .replace(/™/g, "")
    .replace(/[®©:]/g, "")
    .replace(/\s+/g, " ")
    .trim();

  const url = `https://www.metacritic.com/search/${encodeURIComponent(query)}/?page=1&category=13`;
  const res = await fetch(url, {
    headers: {
      "User-Agent": UA,
      Referer: "https://www.metacritic.com/",
    },
  });

  if (!res.ok) return null;

  const html = await res.text();
  const match = html.match(/Metascore (\d+) out/);
  return match && match[1] !== "0" ? match[1] : null;
}

function parseCsv(text) {
  const lines = text.replace(/\r/g, "").trim().split("\n");
  const header = lines[0];
  const hasMetascore = header.includes("Metascore");
  const rows = lines.slice(1).map((line) => {
    const parts = line.split(",");
    return {
      title: parts[0] || "",
      time: (parts[1] || "").trim(),
      hype: parts[2] || "",
      started: parts[3] || "",
      metascore: hasMetascore ? (parts[4] || "").trim() : "",
    };
  });
  return { rows };
}

function toCsv(rows) {
  const lines = ["Title,Time to complete,Hype,Already started?,Metascore"];
  for (const r of rows) {
    lines.push([r.title, r.time, r.hype, r.started, r.metascore].join(","));
  }
  return lines.join("\n");
}

async function main() {
  const csv = fs.readFileSync(CSV_PATH, "utf-8");
  const { rows } = parseCsv(csv);

  // Clear invalid "0" scores from previous runs
  rows.forEach((r) => { if (r.metascore === "0") r.metascore = ""; });
  const toUpdate = rows.filter((r) => r.title && !r.metascore);
  console.log(
    `Found ${rows.length} games, ${toUpdate.length} need Metascore.\n`
  );

  if (toUpdate.length === 0) {
    console.log("All games already have Metascores!");
    return;
  }

  for (let i = 0; i < toUpdate.length; i++) {
    const row = toUpdate[i];
    process.stdout.write(
      `[${i + 1}/${toUpdate.length}] "${row.title}" ... `
    );

    try {
      const score = await getMetascore(row.title);
      if (score) {
        row.metascore = score;
        console.log(score);
      } else {
        console.log("not found");
      }
    } catch (err) {
      console.log(`error: ${err.message}`);
    }

    if (i < toUpdate.length - 1) await sleep(DELAY_MS);
  }

  const output = toCsv(rows);
  fs.writeFileSync(CSV_PATH, output, "utf-8");
  console.log(`\nDone! Updated CSV with Metascore column.`);
}

main().catch(console.error);
