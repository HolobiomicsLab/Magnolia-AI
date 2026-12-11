import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import { chmodSync, existsSync, mkdirSync, mkdtempSync, readdirSync, rmSync, symlinkSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { dirname, join, resolve } from "node:path";
import test from "node:test";
import { pathToFileURL, fileURLToPath } from "node:url";

const __dirname = dirname(fileURLToPath(import.meta.url));
const PLUGIN_ROOT = resolve(__dirname, "..");
const REPO_ROOT = resolve(PLUGIN_ROOT, "../..");
const FRONT_ROOT = existsSync(
  "/home/tjiang/repos/project_magnolia-front/opencode_cc_mem/router_runner/front.py",
)
  ? "/home/tjiang/repos/project_magnolia-front"
  : REPO_ROOT;
const PYTHON_BIN = existsSync("/home/tjiang/repos/project_magnolia/.venv/bin/python3")
  ? "/home/tjiang/repos/project_magnolia/.venv/bin/python3"
  : "python3";

const notebook = await import(
  pathToFileURL(resolve(PLUGIN_ROOT, "dist", "notebook.js")).href
);

test("D4 notebook & collegium Python probes stay ASCII and enforce H1 PTY on share --yes", () => {
  for (const script of [
    notebook.NOTEBOOK_LIST_PY,
    notebook.NOTEBOOK_READ_PY,
    notebook.STAGING_ACT_PY,
    notebook.COLLEGIUM_PROBE_PY,
  ]) {
    assert.equal(/^[\x00-\x7f]*$/.test(script), true);
  }

  assert.equal(notebook.assertEntryId("20261207_lesson.md"), "20261207_lesson.md");
  assert.equal(notebook.assertEntryId("workspace:haddock3"), "workspace:haddock3");
  for (const bad of ["", "../secret.md", "/etc/passwd", "foo\\bar.md", "bad\0.md"]) {
    assert.throws(() => notebook.assertEntryId(bad));
  }

  const target = { mode: "local", repoRoot: REPO_ROOT, pythonBin: PYTHON_BIN };
  const previewSpec = notebook.buildPreviewCollegiumDraftSpec(target, {
    draftId: "drf_1234",
  });
  assert.equal(previewSpec.args.includes("--yes"), false);
  assert.throws(() =>
    notebook.buildPreviewCollegiumDraftSpec(target, { draftId: "--help" }),
  );
  assert.equal("buildShareCollegiumDraftSpec" in notebook, false);
});

test("D4 Notebook 3-tier list/read and staging confirm/park/reject + Collegium no-token status", () => {
  const tempRoot = mkdtempSync(join(tmpdir(), "magnolia-d4-"));
  try {
    const codeDir = join(tempRoot, "opencode_cc_mem");
    const projDir = join(codeDir, "projects", "front");
    const stagingDir = join(projDir, ".magnolia", "staging");
    const entriesDir = join(projDir, ".magnolia", "entries");
    const skillDir = join(codeDir, ".opencode", "skills", "docking-site-definition");
    const projectSkillDir = join(projDir, ".opencode", "skills", "project-skill");
    const rulesDir = join(codeDir, "rules");
    mkdirSync(stagingDir, { recursive: true });
    mkdirSync(entriesDir, { recursive: true });
    mkdirSync(skillDir, { recursive: true });
    mkdirSync(projectSkillDir, { recursive: true });
    mkdirSync(rulesDir, { recursive: true });

    // Point compchem-memory module import at real source when present.
    const realMemSrc = join(FRONT_ROOT, "opencode_cc_mem", "mcp-servers", "compchem-memory", "src");
    const entryOne = "20261207_010101_keep_ligand_cutoff.md";
    const entryTwo = "20261207_010202_reject_noise_note.md";
    writeFileSync(
      join(stagingDir, entryOne),
      [
        "---",
        "id: '20261207_010101'",
        "title: Keep ligand restraint cutoff tight",
        "type: parameter_guidance",
        "confidence: 0.85",
        "observation_count: 2",
        "source: opencode_distill",
        "tags: [gromacs, restraint]",
        "tools: [execute]",
        "observed_in_sessions: [ses_test_1]",
        "---",
        "",
        "Use w_air = 0.01 for flexref weights_params during Equilibration step 1.",
        "",
      ].join("\n"),
      "utf8",
    );
    writeFileSync(
      join(stagingDir, entryTwo),
      [
        "---",
        "id: '20261207_010202'",
        "title: Temporary debug observation",
        "type: note",
        "confidence: 0.3",
        "observation_count: 1",
        "source: auto",
        "---",
        "",
        "Noisy scratch note to reject.",
        "",
      ].join("\n"),
      "utf8",
    );
    writeFileSync(
      join(skillDir, "SKILL.md"),
      "---\nname: docking-site-definition\ndescription: Define binding pocket residues cleanly.\n---\n\nAlways inspect pocket waters.\n",
      "utf8",
    );
    writeFileSync(
      join(projectSkillDir, "SKILL.md"),
      "---\nname: project-skill\ndescription: A project-only protocol.\n---\n\nRun the project check.\n",
      "utf8",
    );
    writeFileSync(join(codeDir, "AGENTS.md"), "# Doctrine\nAlways cite data provenance.\n", "utf8");
    writeFileSync(join(rulesDir, "memory-setup.md"), "# Memory Rule\nFollow provenance.\n", "utf8");

    const envWithMem = {
      ...process.env,
      PYTHONPATH: existsSync(realMemSrc)
        ? `${realMemSrc}${process.env.PYTHONPATH ? `:${process.env.PYTHONPATH}` : ""}`
        : process.env.PYTHONPATH || "",
    };

    const runSpec = (spec) =>
      spawnSync(spec.command, spec.args, {
        cwd: spec.cwd,
        input: spec.stdinText,
        encoding: "utf8",
        env: envWithMem,
      });

    const target = { mode: "local", repoRoot: tempRoot, pythonBin: PYTHON_BIN };

    // 1) List staging & skills
    const listStaging = runSpec(notebook.buildListNotebookSpec(target, { lane: "front", tier: "staging" }));
    assert.equal(listStaging.status, 0, listStaging.stderr);
    const stParsed = notebook.parseLastJsonLine(listStaging.stdout, "list staging");
    assert.equal(stParsed.ok, true);
    assert.equal(stParsed.counts.staging, 2);
    assert.equal(stParsed.counts.entries, 0);
    assert.equal(stParsed.counts.skills, 4);
    assert.equal(stParsed.entries[0].group, "memory");
    assert.equal(stParsed.entries[0].origin, "project");

    // 1b) Knowledge tier: delivery groups and origin (P0)
    const listSkills = runSpec(notebook.buildListNotebookSpec(target, { lane: "front", tier: "skills" }));
    assert.equal(listSkills.status, 0, listSkills.stderr);
    const skParsed = notebook.parseLastJsonLine(listSkills.stdout, "list skills");
    assert.equal(skParsed.counts.skills, 4);
    const byName = Object.fromEntries(skParsed.entries.map((e) => [e.name, e]));
    assert.equal(byName["AGENTS.md"].group, "always-on");
    assert.equal(byName["AGENTS.md"].origin, "repo");
    assert.equal(byName["memory-setup.md"].group, "always-on");
    assert.equal(byName["memory-setup.md"].origin, "repo");
    assert.equal(byName["docking-site-definition"].group, "on-demand");
    assert.equal(byName["docking-site-definition"].origin, "repo");
    assert.equal(byName["project-skill"].group, "on-demand");
    assert.equal(byName["project-skill"].origin, "project");
    // Always-on rows come before on-demand rows.
    assert.deepEqual([...new Set(skParsed.entries.map((e) => e.group))], ["always-on", "on-demand"]);

    // 1c) A launcher-created .opencode symlink must not duplicate repo skills.
    const linkedProj = join(codeDir, "projects", "linked");
    mkdirSync(linkedProj, { recursive: true });
    symlinkSync(join(codeDir, ".opencode"), join(linkedProj, ".opencode"));
    const linkedParsed = notebook.parseLastJsonLine(
      runSpec(notebook.buildListNotebookSpec(target, { lane: "linked", tier: "skills" })).stdout,
      "list linked skills",
    );
    assert.equal(linkedParsed.counts.skills, 3);
    assert.equal(
      linkedParsed.entries.filter((e) => e.name === "docking-site-definition").length,
      1,
    );
    assert.equal(linkedParsed.entries.find((e) => e.name === "docking-site-definition").origin, "repo");

    // 2) Read full staging entry
    const readRes = runSpec(notebook.buildReadNotebookEntrySpec(target, { lane: "front", tier: "staging", entryId: entryOne }));
    assert.equal(readRes.status, 0, readRes.stderr);
    const readParsed = notebook.parseLastJsonLine(readRes.stdout, "read staging");
    assert.equal(readParsed.ok, true);
    assert.equal(readParsed.title, "Keep ligand restraint cutoff tight");
    assert.deepEqual(readParsed.tags, ["gromacs", "restraint"]);
    assert.deepEqual(readParsed.sessions, ["ses_test_1"]);
    assert.match(readParsed.bodyMarkdown, /Use w_air = 0\.01/);

    // 3) Read skill entry
    const skillRead = runSpec(notebook.buildReadNotebookEntrySpec(target, { lane: "front", tier: "skills", entryId: "workspace:docking-site-definition" }));
    const skillParsed = notebook.parseLastJsonLine(skillRead.stdout, "read skill");
    assert.equal(skillParsed.ok, true);
    assert.match(skillParsed.bodyMarkdown, /Always inspect pocket waters/);

    // 4) Park, unpark, confirm -> entries, and reject -> archive (when compchem_memory is available)
    if (existsSync(realMemSrc)) {
      const parkRes = runSpec(notebook.buildActStagingEntrySpec(target, { lane: "front", entryId: entryOne, action: "park" }));
      const parkParsed = notebook.parseLastJsonLine(parkRes.stdout, "park");
      assert.equal(parkParsed.ok, true, parkParsed.message);
      assert.equal(parkParsed.status, "parked");

      const afterPark = notebook.parseLastJsonLine(
        runSpec(notebook.buildListNotebookSpec(target, { lane: "front", tier: "staging" })).stdout,
        "after park",
      );
      assert.equal(afterPark.counts.parked, 1);

      const unparkParsed = notebook.parseLastJsonLine(
        runSpec(notebook.buildActStagingEntrySpec(target, { lane: "front", entryId: entryOne, action: "unpark" })).stdout,
        "unpark",
      );
      assert.equal(unparkParsed.ok, true);
      assert.equal(unparkParsed.status, "unparked");

      const confirmParsed = notebook.parseLastJsonLine(
        runSpec(notebook.buildActStagingEntrySpec(target, { lane: "front", entryId: entryOne, action: "confirm" })).stdout,
        "confirm",
      );
      assert.equal(confirmParsed.ok, true, confirmParsed.message);
      assert.equal(confirmParsed.status, "confirmed");
      assert.equal(existsSync(join(entriesDir, entryOne)), true);
      assert.equal(existsSync(join(stagingDir, entryOne)), false);

      const rejectParsed = notebook.parseLastJsonLine(
        runSpec(notebook.buildActStagingEntrySpec(target, { lane: "front", entryId: entryTwo, action: "reject" })).stdout,
        "reject",
      );
      assert.equal(rejectParsed.ok, true, rejectParsed.message);
      assert.equal(rejectParsed.status, "rejected");
      assert.equal(existsSync(join(stagingDir, entryTwo)), false);
      assert.ok(readdirSync(join(projDir, ".magnolia", "archive")).includes(entryTwo));

      // Conflict detection -> conflict_hold -> confirm_acknowledge
      const entryConflict = "20261207_010303_conflict_ligand_cutoff.md";
      writeFileSync(
        join(stagingDir, entryConflict),
        [
          "---",
          "id: '20261207_010303'",
          "title: Keep ligand restraint cutoff loose",
          "type: parameter_guidance",
          "confidence: 0.85",
          "observation_count: 1",
          "source: opencode_distill",
          "tags: [gromacs, restraint]",
          "tools: [execute]",
          "observed_in_sessions: [ses_test_2]",
          "---",
          "",
          "Use w_air = 0.25 for flexref weights_params during Equilibration step 1.",
          "",
        ].join("\n"),
        "utf8",
      );
      const conflictHold = notebook.parseLastJsonLine(
        runSpec(notebook.buildActStagingEntrySpec(target, { lane: "front", entryId: entryConflict, action: "confirm" })).stdout,
        "confirm conflict hold",
      );
      assert.equal(conflictHold.ok, false);
      assert.equal(conflictHold.status, "conflict_hold");
      assert.ok(conflictHold.conflictCandidates.length >= 1);

      const ackConfirm = notebook.parseLastJsonLine(
        runSpec(notebook.buildActStagingEntrySpec(target, { lane: "front", entryId: entryConflict, action: "confirm_acknowledge" })).stdout,
        "confirm acknowledge",
      );
      assert.equal(ackConfirm.ok, true, ackConfirm.message);
      assert.equal(ackConfirm.status, "confirmed");
      assert.equal(existsSync(join(entriesDir, entryConflict)), true);
    }

    // 4b) B2 symlink escape confinement across staging, entries, skills, and rules
    const outsideSecret = join(tempRoot, "outside-note.md");
    writeFileSync(outsideSecret, "---\ntitle: SECRET_OUTSIDE\n---\nDO_NOT_LEAK\n", "utf8");
    const symEntry = "20261207_999999_escape.md";
    symlinkSync(outsideSecret, join(stagingDir, symEntry));
    symlinkSync(outsideSecret, join(entriesDir, symEntry));
    symlinkSync(outsideSecret, join(rulesDir, "escape-rule.md"));
    const symSkillDir = join(codeDir, ".opencode", "skills", "escape-skill");
    mkdirSync(symSkillDir, { recursive: true });
    symlinkSync(outsideSecret, join(symSkillDir, "SKILL.md"));

    for (const tier of ["staging", "entries", "skills"]) {
      const listed = notebook.parseLastJsonLine(
        runSpec(notebook.buildListNotebookSpec(target, { lane: "front", tier })).stdout,
        `list ${tier} with symlinks`,
      );
      assert.equal(listed.entries.some((e) => e.id.includes("escape")), false);
    }
    for (const [tier, badId] of [
      ["staging", symEntry],
      ["entries", symEntry],
      ["skills", "rule:escape-rule"],
      ["skills", "workspace:escape-skill"],
    ]) {
      const readBad = notebook.parseLastJsonLine(
        runSpec(notebook.buildReadNotebookEntrySpec(target, { lane: "front", tier, entryId: badId })).stdout,
        `reject symlink read ${tier}:${badId}`,
      );
      assert.equal(readBad.ok, false);
    }
    const actBad = notebook.parseLastJsonLine(
      runSpec(notebook.buildActStagingEntrySpec(target, { lane: "front", entryId: symEntry, action: "confirm" })).stdout,
      "reject symlink staging action",
    );
    assert.equal(actBad.ok, false);

    // 5) Real project_magnolia-front staging read-only check
    if (existsSync(`${FRONT_ROOT}/opencode_cc_mem/projects/front/.magnolia/staging`)) {
      const realFront = runSpec(
        notebook.buildListNotebookSpec(
          { mode: "local", repoRoot: FRONT_ROOT, pythonBin: PYTHON_BIN },
          { lane: "front", tier: "staging", query: "cwd" },
        ),
      );
      assert.equal(realFront.status, 0, realFront.stderr);
      const rfParsed = notebook.parseLastJsonLine(realFront.stdout, "real front staging");
      assert.equal(rfParsed.ok, true);
      assert.ok(rfParsed.counts.staging > 0);
      assert.ok(rfParsed.entries.length >= 1);
    }

    // 6) Collegium probe runs cleanly with isolated HOME (never exposes token)
    const colSpec = notebook.buildCollegiumStatusSpec(target, {});
    const colOut = spawnSync(colSpec.command, colSpec.args, {
      cwd: colSpec.cwd,
      input: colSpec.stdinText,
      encoding: "utf8",
      env: { ...process.env, HOME: tempRoot },
    });
    assert.equal(colOut.status, 0, colOut.stderr);
    const colParsed = notebook.parseLastJsonLine(colOut.stdout, "collegium status");
    assert.equal(colParsed.ok, true);
    assert.equal(colParsed.configured, false);
    assert.equal("token" in colParsed, false);

    // 7) B1 real collegium drafts list parser + unconfigured preview guard
    const fakeHome = join(tempRoot, "fake-col-home");
    const profDir = join(fakeHome, ".config", "collegium", "profiles");
    const binDir = join(tempRoot, "fake-bin");
    mkdirSync(profDir, { recursive: true });
    mkdirSync(binDir, { recursive: true });
    writeFileSync(
      join(profDir, "default.json"),
      JSON.stringify({ member_id: "mem_alice", server_url: "https://hub.example.org", kind: "person" }),
      "utf8",
    );
    const fakeCli = join(binDir, "collegium");
    writeFileSync(
      fakeCli,
      [
        "#!/bin/sh",
        'if [ "$3" = "drafts" ] && [ "$4" = "list" ]; then',
        '  echo "drf_7890  project front  drafted 2026-12-07 10:15 UTC  kept until 2026-12-14"',
        "  exit 0",
        "fi",
        "exit 2",
      ].join("\n"),
      "utf8",
    );
    chmodSync(fakeCli, 0o755);

    const mockColOut = spawnSync(colSpec.command, colSpec.args, {
      cwd: colSpec.cwd,
      input: colSpec.stdinText,
      encoding: "utf8",
      env: { ...process.env, HOME: fakeHome, COLLEGIUM_BIN: fakeCli },
    });
    assert.equal(mockColOut.status, 0, mockColOut.stderr);
    const mockColParsed = notebook.parseLastJsonLine(mockColOut.stdout, "mock collegium drafts list");
    assert.equal(mockColParsed.configured, true);
    assert.equal(mockColParsed.memberId, "mem_alice");
    assert.equal(mockColParsed.drafts.length, 1);
    assert.equal(mockColParsed.drafts[0].draftId, "drf_7890");
    assert.equal(mockColParsed.drafts[0].project, "front");
    assert.equal(mockColParsed.drafts[0].createdAt, "2026-12-07 10:15 UTC");
    assert.equal(mockColParsed.drafts[0].source, "kept until 2026-12-14");

    const unconfPreviewSpec = notebook.buildPreviewCollegiumDraftSpec(target, { draftId: "drf_7890" });
    const unconfPreviewOut = spawnSync(unconfPreviewSpec.command, unconfPreviewSpec.args, {
      cwd: unconfPreviewSpec.cwd,
      input: unconfPreviewSpec.stdinText,
      encoding: "utf8",
      env: { ...process.env, HOME: tempRoot, COLLEGIUM_BIN: fakeCli },
    });
    assert.equal(unconfPreviewOut.status, 0, unconfPreviewOut.stderr);
    const unconfPreviewParsed = notebook.parseLastJsonLine(unconfPreviewOut.stdout, "preview draft unconfigured");
    assert.equal(unconfPreviewParsed.ok, false);
    assert.equal(unconfPreviewParsed.command, "collegium share --draft drf_7890");
    assert.equal(unconfPreviewParsed.command.includes("--yes"), false);
  } finally {
    rmSync(tempRoot, { recursive: true, force: true });
  }
});

test("D4 notebook builders reject an empty project instead of defaulting to front", () => {
  const target = { mode: "local", repoRoot: "/tmp/repo", pythonBin: "python3" };
  assert.throws(
    () => notebook.buildListNotebookSpec(target, { lane: "", tier: "entries" }),
    /Invalid lane/,
  );
  assert.throws(
    () => notebook.buildReadNotebookEntrySpec(target, { lane: "", tier: "entries", entryId: "x" }),
    /Invalid lane/,
  );
  assert.throws(
    () => notebook.buildActStagingEntrySpec(target, { lane: "", entryId: "x", action: "park" }),
    /Invalid lane/,
  );
});
