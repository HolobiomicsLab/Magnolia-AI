const guideMenu = document.querySelector(".guide-menu");
if (guideMenu && window.matchMedia("(max-width: 830px)").matches) {
  guideMenu.open = false;
}

const search = document.querySelector("[data-search]");
if (search) {
  const input = search.querySelector("input");
  const results = search.querySelector(".search-results");
  const status = search.querySelector(".search-status");
  const french = document.documentElement.lang === "fr";
  const normalize = (text) => text.normalize("NFD").replace(/\p{Diacritic}/gu, "").toLowerCase();
  const resultLabel = french ? "résultat(s)" : "result(s)";

  fetch(new URL("../search.json", document.currentScript.src))
    .then((response) => {
      if (!response.ok) throw new Error("Search index unavailable");
      return response.json();
    })
    .then((index) => {
      const entries = index.map((item) => ({
        ...item,
        titleText: normalize(item.page + " " + item.heading),
        bodyText: normalize(item.text),
      }));
      input.addEventListener("input", () => {
        const words = normalize(input.value).trim().split(/\s+/).filter(Boolean);
        results.replaceChildren();
        status.textContent = "";
        if (!words.length) return;

        const matches = entries
          .filter((item) => words.every((word) => item.titleText.includes(word) || item.bodyText.includes(word)))
          .map((item) => ({
            ...item,
            rank: words.filter((word) => item.titleText.includes(word)).length * 2 + Number(item.lang === document.documentElement.lang),
          }))
          .sort((left, right) => right.rank - left.rank)
          .slice(0, 8);

        for (const match of matches) {
          const li = document.createElement("li");
          const link = document.createElement("a");
          const page = document.createElement("small");
          link.href = match.url;
          link.lang = match.lang;
          link.textContent = match.heading;
          page.textContent = match.page;
          link.append(page);
          li.append(link);
          results.append(li);
        }
        status.textContent = matches.length ? `${matches.length} ${resultLabel}` : search.dataset.empty;
      });
      search.hidden = false;
    })
    .catch(() => { search.hidden = true; });
}
