export const $ = (selector, root = document) => root.querySelector(selector);
export const $$ = (selector, root = document) => [...root.querySelectorAll(selector)];

export function escapeHTML(value) {
  return String(value ?? "").replace(/[&<>"']/g, char => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
  })[char]);
}

const h = escapeHTML;
const labels = {
  dot: ["·", "Dot ball"], single: ["1", "One run"], two: ["2", "Two runs"],
  three: ["3", "Three runs"], four: ["4", "Four runs"], six: ["6", "Six runs"],
  wicket: ["W", "Wicket"], wide: ["Wd", "Wide"], no_ball: ["Nb", "No-ball"],
};
const timeFormat = new Intl.DateTimeFormat("en-IN", { hour: "numeric", minute: "2-digit" });

function nameOf(match, id) {
  return match?.teams.find(team => team.id === id)?.name || "Batting side";
}

function chip(outcome) {
  const [text, label] = labels[outcome] || ["–", "Delivery"];
  return `<span class="ball-chip ${h(outcome)}" role="img" aria-label="${label}" title="${label}">${text}</span>`;
}

function matchSituation(match, ball) {
  if (!ball) return "Waiting for the first delivery";
  if (ball.result) {
    if (!ball.result.winner) return "Match tied · Next match starting soon";
    const { winner, margin, unit } = ball.result;
    return `${nameOf(match, winner)} won by ${margin} ${margin === 1 ? unit.slice(0, -1) : unit}`;
  }
  if (ball.inningsEnded) return "Innings break";
  if (ball.target !== null) return `${nameOf(match, ball.score.team)} need ${ball.runsNeeded} from ${ball.ballsRemaining} balls`;
  return `${nameOf(match, ball.score.team)} batting`;
}

export function renderHero(match, ball) {
  if (!match) return;
  $("#match-title").textContent = match.name;
  $("#venue").textContent = match.venue;
  $("#hero-innings").textContent = `${match.format} · Innings ${ball?.inningsNumber || 1} of 2`;
  $("#hero-round").textContent = `Match ${ball?.cycle || 1}`;
  const sides = match.teams.map((team, index) => {
    const score = [ball?.score, ball?.previousScore].find(item => item?.team === team.id);
    const figure = score ? `${score.runs}/${score.wickets}` : "–";
    const overs = score ? `${score.overs} / ${match.oversLimit} overs` : "Yet to bat";
    return `<div class="hero-team${index ? " away" : ""}">
      <span class="team-crest ${h(team.color)}" aria-hidden="true">${h(team.code[0])}</span>
      <div class="team-detail"><span class="team-name">${h(team.name)}</span>
        <strong class="team-score${score ? "" : " standby"}">${h(figure)}</strong>
        <span class="team-overs">${h(overs)}</span>
      </div></div>`;
  });
  $("#hero-teams").innerHTML = sides.join('<span class="versus" aria-hidden="true">VS</span>');
  $("#hero-situation").innerHTML = `<span class="hero-indicator" aria-hidden="true"></span>${h(matchSituation(match, ball))}`;
  $("#hero-rate strong").textContent = ball ? ball.score.runRate.toFixed(2) : "–";
  $("#score-hero").setAttribute("aria-busy", "false");
}

export function renderFeed(ball, history, filter, limit, feedProblem) {
  if (ball) {
    const legalCount = ball.score.legalBalls % 6 || (ball.overEnded && ball.score.legalBalls ? 6 : 0);
    const empty = ball.overEnded ? 0 : 6 - legalCount;
    const runs = ball.overRuns;
    $("#recent-over").innerHTML = `<div class="over-label"><span>${ball.overEnded ? "Completed over" : "This over"}</span>
      <strong>Over ${ball.over} · ${runs} ${runs === 1 ? "run" : "runs"}</strong></div>
      <div class="over-balls">${ball.recent.map(delivery => chip(delivery.outcome)).join("")}
      ${"<span class='ball-chip placeholder' aria-hidden='true'></span>".repeat(empty)}</div>`;
  }
  const entries = filter === "highlights"
    ? history.filter(item => item.wicket || item.outcome === "four" || item.outcome === "six")
    : history;
  if (!entries.length) {
    const copy = feedProblem || (filter === "highlights" ? "Boundaries and wickets will appear here." : "Waiting for the first delivery.");
    $("#feed").innerHTML = `<p class="empty">${h(copy)}${feedProblem ? ' <button type="button" class="text-button" data-retry>Retry</button>' : ""}</p>`;
    return;
  }
  $("#feed").innerHTML = `<ol class="feed">${entries.slice(0, limit).map(item => `<li class="feed-row">
    <span class="over-position" title="Delivery ${item.seq}">${h(item.label.replace(/ (wd|nb)$/, ""))}</span>
    ${chip(item.outcome)}
    <div class="feed-text"><strong>${h(item.bowler)} to ${h(item.batter)}</strong><p>${h(item.commentary)}</p></div>
    </li>`).join("")}</ol>
    ${limit < entries.length ? '<button class="text-button feed-more" type="button" data-more>Show more deliveries</button>' : ""}`;
}

function strikeRate(row) {
  return row.balls ? (row.runs * 100 / row.balls).toFixed(1) : "–";
}

export function renderScorecard(data, offline = false, problem = "") {
  const root = $("#scorecard");
  $("#scorecard-status").textContent = offline && data ? "Last saved scorecard" : "";
  if (!data) {
    root.innerHTML = `<p class="empty">${h(problem || "Loading batting and bowling figures…")}</p>`;
    return;
  }
  if (!data.innings.length) {
    root.innerHTML = '<p class="empty">Batting and bowling figures appear after the first delivery.</p>';
    return;
  }
  const expanded = new Map($$("details", root).map(section => [Number(section.dataset.innings), section.open]));
  root.innerHTML = data.innings.map((card, index) => {
    const score = card.score;
    const open = expanded.has(card.innings) ? expanded.get(card.innings) : index === data.innings.length - 1;
    return `<details class="scorecard-group" data-innings="${card.innings}"${open ? " open" : ""}>
      <summary>${h(nameOf(data.match, score.team))} · ${score.runs}/${score.wickets} (${h(score.overs)} ov)</summary>
      <h3>Batting</h3>
      <div class="table-wrap">
        <table class="score-table" aria-label="Batting figures">
          <thead><tr><th scope="col">Batter</th><th scope="col" class="dismissal-heading">Status</th>
            <th scope="col"><abbr title="Runs">R</abbr></th><th scope="col"><abbr title="Balls">B</abbr></th>
            <th scope="col">4s</th><th scope="col">6s</th><th scope="col"><abbr title="Strike rate">SR</abbr></th></tr></thead>
          <tbody>${card.batting.map(row => `<tr><td>${h(row.name)}${row.onStrike ? ' <span class="on-strike" title="On strike">*</span>' : ""}</td>
            <td><span class="dismissal">${h(row.dismissed || "not out")}</span></td><td>${row.runs}</td>
            <td>${row.balls}</td><td>${row.fours}</td><td>${row.sixes}</td><td>${strikeRate(row)}</td></tr>`).join("")}</tbody>
        </table>
      </div>
      <p class="scorecard-detail">Extras ${card.extras}${card.yetToBat.length ? ` · Yet to bat ${h(card.yetToBat.join(", "))}` : ""}</p>
      <h3>Bowling</h3>
      <div class="table-wrap">
        <table class="score-table" aria-label="Bowling figures">
          <thead><tr><th scope="col">Bowler</th><th scope="col"><abbr title="Overs">O</abbr></th>
            <th scope="col"><abbr title="Runs">R</abbr></th><th scope="col"><abbr title="Wickets">W</abbr></th>
            <th scope="col"><abbr title="Wides">WD</abbr></th><th scope="col"><abbr title="No-balls">NB</abbr></th></tr></thead>
          <tbody>${card.bowling.map(row => `<tr><td>${h(row.name)}</td><td>${h(row.overs)}</td><td>${row.runs}</td>
            <td>${row.wickets}</td><td>${row.wides}</td><td>${row.noBalls}</td></tr>`).join("")}</tbody>
        </table>
      </div>
      ${card.highlights?.length ? `<section class="innings-summary"><h3>Innings highlights</h3>
        <ul>${card.highlights.map(line => `<li>${h(line)}</li>`).join("")}</ul></section>` : ""}
    </details>`;
  }).join("");
}

export function renderLeaderboard(rows, problem = "") {
  if (!rows?.length) {
    $("#leaderboard").innerHTML = `<p class="empty compact">${h(problem || (rows ? "Scores appear when the first prediction is settled." : "Loading the standings…"))}</p>`;
    return;
  }
  $("#leaderboard").innerHTML = `<ol class="leader-list">${rows.slice(0, 50).map(row => `<li>
    <span class="leader-rank" aria-label="Rank ${row.rank}">${row.rank}</span>
    <span class="leader-name">${h(row.name)}</span><span class="leader-points">${row.points} pts</span>
  </li>`).join("")}</ol>`;
}

export function renderChat(messages, userId, problem = "") {
  const log = $("#chat-log");
  if (!messages?.length) {
    log.innerHTML = `<p class="empty">${h(problem || (messages ? "The chat is empty. Say hello to the other fans." : "Loading messages…"))}</p>`;
    return;
  }
  const nearEnd = log.scrollHeight - log.clientHeight - log.scrollTop < 70;
  const shownIds = new Set($$("[data-message-id]", log).map(row => Number(row.dataset.messageId)));
  const firstShown = Number($("[data-message-id]", log)?.dataset.messageId || 0);
  if (!firstShown || messages[0].id < firstShown) {
    log.replaceChildren();
    shownIds.clear();
  }
  for (const message of messages) {
    if (shownIds.has(message.id)) continue;
    const time = timeFormat.format(new Date(message.createdAt));
    log.insertAdjacentHTML("beforeend", `<article class="chat-entry${message.userId === userId ? " mine" : ""}" data-message-id="${message.id}">
      <span class="chat-avatar" aria-hidden="true">${h([...message.name][0]?.toUpperCase())}</span>
      <div><strong>${h(message.name)}</strong><time datetime="${h(message.createdAt)}">${h(time)}</time><p>${h(message.text)}</p></div>
    </article>`);
  }
  for (const element of $$("[data-message-id]", log)) {
    element.classList.toggle("mine", messages.some(message => message.id === Number(element.dataset.messageId) && message.userId === userId));
    if (Number(element.dataset.messageId) < messages[0].id) element.remove();
  }
  if (nearEnd || !firstShown) log.scrollTop = log.scrollHeight;
}
