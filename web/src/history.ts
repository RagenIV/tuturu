import "./style.css";
import { HISTORY } from "./history-data";

const toc = document.querySelector<HTMLElement>("#toc")!;
const root = document.querySelector<HTMLElement>("#carriers")!;

for (const c of HISTORY) {
  const link = document.createElement("a");
  link.href = `#${c.id}`;
  link.textContent = c.name;
  toc.append(link);

  const section = document.createElement("section");
  section.id = c.id;
  section.className = "carrier";
  const h2 = document.createElement("h2");
  h2.textContent = c.name;
  const summary = document.createElement("p");
  summary.className = "summary";
  summary.textContent = c.summary;
  section.append(h2, summary);
  if (c.wiki) {
    const wiki = document.createElement("p");
    wiki.className = "wiki";
    wiki.innerHTML = `Подробнее: <a target="_blank" rel="noopener"></a>`;
    const a = wiki.querySelector("a")!;
    a.href = c.wiki;
    a.textContent = "статья в Википедии";
    section.append(wiki);
  }

  const list = document.createElement("ol");
  list.className = "timeline";
  for (const e of c.events) {
    const li = document.createElement("li");
    if (e.notable) li.className = "notable";
    li.innerHTML = `<span class="when"></span><div><p></p><a class="src" target="_blank" rel="noopener"></a></div>`;
    li.querySelector(".when")!.textContent = e.when;
    li.querySelector("p")!.textContent = e.text;
    const src = li.querySelector<HTMLAnchorElement>(".src")!;
    src.href = e.source.url;
    src.textContent = `Источник: ${e.source.title}`;
    list.append(li);
  }
  section.append(list);
  if (c.gaps) {
    const gaps = document.createElement("p");
    gaps.className = "gaps";
    gaps.textContent = c.gaps;
    section.append(gaps);
  }
  root.append(section);
}

if (location.hash) document.querySelector(location.hash)?.scrollIntoView();
