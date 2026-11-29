const steps = document.querySelector("#steps");
const title = document.querySelector("#step-title");
const detail = document.querySelector("#step-detail");
const counter = document.querySelector("#step-counter");
const source = document.querySelector("#step-source");
const sourceLink = source.querySelector("a");
const play = document.querySelector("#start-replay");
let timer;

fetch("/demo/replay.json").then((response) => {
  if (!response.ok) throw new Error("The recorded run could not be loaded.");
  return response.json();
}).then(({ milestones }) => {
  let current = 0;
  const buttons = milestones.map(({ label }, index) => {
    const button = document.createElement("button");
    button.textContent = label;
    button.addEventListener("click", () => {
      stop();
      show(index);
    });
    const item = document.createElement("li");
    item.append(button);
    steps.append(item);
    return button;
  });
  function show(index) {
    current = index;
    counter.textContent = `Step ${index + 1} of ${milestones.length}`;
    counter.hidden = false;
    title.textContent = milestones[index].label;
    detail.textContent = milestones[index].detail;
    const citation = milestones[index].citation;
    source.hidden = !citation;
    if (citation) {
      sourceLink.textContent = citation.title;
      sourceLink.href = `https://pubmed.ncbi.nlm.nih.gov/${encodeURIComponent(citation.pmid)}/`;
    } else {
      sourceLink.removeAttribute("href");
    }
    buttons.forEach((button, position) => button.setAttribute("aria-current", position === index ? "step" : "false"));
  }
  function stop() {
    clearInterval(timer);
    timer = undefined;
    play.textContent = "Play replay";
  }
  play.addEventListener("click", () => {
    if (timer) { stop(); return; }
    if (current === milestones.length - 1) show(0);
    play.textContent = "Pause replay";
    timer = setInterval(() => {
      show(current + 1);
      if (current === milestones.length - 1) stop();
    }, 1800);
  });
  show(0);
  play.disabled = false;
}).catch(() => { detail.textContent = "The recorded run could not be loaded."; });

const graph = document.querySelector("#recovery-graph");

if (graph) {
  const nodes = graph.querySelectorAll("[data-node]");
  const panels = graph.querySelectorAll("[data-evidence]");
  const paths = graph.querySelectorAll("[data-links]");

  function selectNode(key) {
    for (const node of nodes) {
      node.setAttribute("aria-pressed", String(node.dataset.node === key));
    }
    for (const panel of panels) {
      panel.hidden = panel.dataset.evidence !== key;
    }
    for (const path of paths) {
      path.classList.toggle("graph-path-active", path.dataset.links.split(" ").includes(key));
    }
  }

  for (const node of nodes) {
    node.addEventListener("click", () => selectNode(node.dataset.node));
  }
  selectNode("fly");
}
