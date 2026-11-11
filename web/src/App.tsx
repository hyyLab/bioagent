import { useCallback, useEffect, useMemo, useState } from "react";
import type { FormEvent } from "react";
import { api } from "./api";
import type {
  AgentEvent, Dataset, EvidenceRecord, Project, ResearchTask, ResultRecord, TableResponse
} from "./types";

type Notice = { kind: "success" | "error" | "info"; text: string };
type MainView = "dashboard" | "workspace";
type WorkspaceTab = "overview" | "trace" | "results" | "evidence" | "report";

const terminalStatuses = new Set([
  "succeeded", "completed_with_review_issues", "failed", "blocked", "rejected",
  "cancelled", "config_required", "workflow_mapping_required", "interrupted"
]);

function formatDate(value?: string) {
  if (!value) return "—";
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? value : date.toLocaleString();
}

function formatBytes(value: number) {
  if (value < 1024) return \`\${value} B\`;
  if (value < 1024 * 1024) return \`\${(value / 1024).toFixed(1)} KB\`;
  if (value < 1024 * 1024 * 1024) return \`\${(value / 1024 / 1024).toFixed(1)} MB\`;
  return \`\${(value / 1024 / 1024 / 1024).toFixed(2)} GB\`;
}

function statusLabel(status: string) {
  const map: Record<string, string> = {
    queued: "Queued", running: "Running", awaiting_approval: "Awaiting approval",
    resume_pending: "Resuming", succeeded: "Completed", completed_with_review_issues: "Completed with review issues",
    blocked: "Blocked by QC", failed: "Failed", rejected: "Rejected",
    cancelled: "Cancelled", cancel_requested: "Cancellation requested",
    config_required: "Galaxy configuration required",
    workflow_mapping_required: "Workflow mapping required",
    interrupted: "Interrupted after restart"
  };
  return map[status] ?? status.replaceAll("_", " ");
}

function StatusPill({ status }: { status: string }) {
  const tone = status === "succeeded" ? "success"
    : status === "running" || status === "queued" || status === "resume_pending" ? "active"
      : status === "awaiting_approval" ? "warning"
        : status === "blocked" || status === "failed" || status === "rejected" ? "danger" : "neutral";
  return <span className={\`status-pill \${tone}\`}>{statusLabel(status)}</span>;
}

function Icon({ name }: { name: string }) {
  const paths: Record<string, string> = {
    grid: "M3 3h7v7H3z M14 3h7v7h-7z M14 14h7v7h-7z M3 14h7v7H3z",
    flask: "M9 3h6 M10 3v6l-5.5 9.2A2 2 0 0 0 6.2 21h11.6a2 2 0 0 0 1.7-2.8L14 9V3 M8 15h8",
    activity: "M3 12h4l3-8 4 16 3-8h4",
    file: "M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z M14 2v6h6 M8 13h8 M8 17h8",
    book: "M4 4.5A2.5 2.5 0 0 1 6.5 2H20v18H6.5A2.5 2.5 0 0 1 4 17.5z M4 17.5A2.5 2.5 0 0 1 6.5 15H20",
    plus: "M12 5v14 M5 12h14",
    arrow: "M5 12h14 M12 5l7 7-7 7",
    upload: "M12 16V4 M7 9l5-5 5 5 M4 20h16",
    play: "m8 5 12 7-12 7z",
    check: "m5 12 4 4L19 6",
    close: "M18 6 6 18 M6 6l12 12",
    clock: "M12 8v4l3 2 M22 12a10 10 0 1 1-20 0 10 10 0 0 1 20 0",
    search: "M11 19a8 8 0 1 1 0-16 8 8 0 0 1 0 16z M21 21l-4.3-4.3",
    chevron: "m6 9 6 6 6-6",
    external: "M14 3h7v7 M21 3l-9 9 M18 13v6a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h6",
    cancel: "M9 9l6 6 M15 9l-6 6 M22 12a10 10 0 1 1-20 0 10 10 0 0 1 20 0"
  };
  return <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true"><path d={paths[name] ?? paths.file} /></svg>;
}

function App() {
  const [projects, setProjects] = useState<Project[]>([]);
  const [tasks, setTasks] = useState<ResearchTask[]>([]);
  const [datasets, setDatasets] = useState<Dataset[]>([]);
  const [selectedProject, setSelectedProject] = useState<Project | null>(null);
  const [selectedTask, setSelectedTask] = useState<ResearchTask | null>(null);
  const [events, setEvents] = useState<AgentEvent[]>([]);
  const [results, setResults] = useState<ResultRecord[]>([]);
  const [evidence, setEvidence] = useState<EvidenceRecord[]>([]);
  const [table, setTable] = useState<TableResponse | null>(null);
  const [view, setView] = useState<MainView>("dashboard");
  const [tab, setTab] = useState<WorkspaceTab>("overview");
  const [notice, setNotice] = useState<Notice | null>(null);
  const [busy, setBusy] = useState(false);
  const [config, setConfig] = useState<Record<string, unknown>>({});
  const [searchTerm, setSearchTerm] = useState("");
  const [resultType, setResultType] = useState("differential_expression");
  const [tableOffset, setTableOffset] = useState(0);

  const [projectName, setProjectName] = useState("");
  const [projectDescription, setProjectDescription] = useState("");
  const [projectOrganism, setProjectOrganism] = useState("hsapiens");
  const [researchQuestion, setResearchQuestion] = useState(
    "Compare treatment and control samples to identify differentially expressed genes, affected pathways, and relevant literature."
  );
  const [inputType, setInputType] = useState<"count_matrix" | "fastq">("count_matrix");
  const [countsDatasetId, setCountsDatasetId] = useState("");
  const [metadataDatasetId, setMetadataDatasetId] = useState("");
  const [fastqDatasetIds, setFastqDatasetIds] = useState<string[]>([]);
  const [controlGroup, setControlGroup] = useState("Control");
  const [treatmentGroup, setTreatmentGroup] = useState("Treated");
  const [countsKind, setCountsKind] = useState("unknown");
  const [provenanceConfirmed, setProvenanceConfirmed] = useState(false);
  const [orientation, setOrientation] = useState("genes_by_samples");
  const [batchColumn, setBatchColumn] = useState("");
  const [minReplicates, setMinReplicates] = useState(2);

  const refreshBase = useCallback(async () => {
    const [p, t, c] = await Promise.all([api.projects(), api.tasks(), api.config()]);
    setProjects(p);
    setTasks(t);
    setConfig(c);
  }, []);

  const refreshProject = useCallback(async (projectId: string) => {
    const [d, t] = await Promise.all([api.datasets(projectId), api.tasks(projectId)]);
    setDatasets(d);
    setTasks((previous) => {
      const others = previous.filter((task) => task.project_id !== projectId);
      return [...others, ...t];
    });
  }, []);

  const refreshTask = useCallback(async (taskId: string) => {
    const [task, eventRows, resultRows, evidenceRows] = await Promise.all([
      api.task(taskId), api.events(taskId), api.results(taskId), api.evidence(taskId)
    ]);
    setSelectedTask(task);
    setEvents(eventRows);
    setResults(resultRows);
    setEvidence(evidenceRows);
    return task;
  }, []);

  useEffect(() => {
    refreshBase().catch((error: Error) => setNotice({ kind: "error", text: error.message }));
  }, [refreshBase]);

  useEffect(() => {
    if (!selectedProject) return;
    refreshProject(selectedProject.id).catch((error: Error) => setNotice({ kind: "error", text: error.message }));
  }, [selectedProject?.id, refreshProject]);

  useEffect(() => {
    if (!selectedTask) return;
    let cancelled = false;
    const refresh = async () => {
      try {
        const task = await api.task(selectedTask.id);
        if (cancelled) return;
        setSelectedTask(task);
        const [eventRows, resultRows, evidenceRows] = await Promise.all([
          api.events(selectedTask.id), api.results(selectedTask.id), api.evidence(selectedTask.id)
        ]);
        if (cancelled) return;
        setEvents(eventRows);
        setResults(resultRows);
        setEvidence(evidenceRows);
      } catch (error) {
        if (!cancelled) setNotice({ kind: "error", text: (error as Error).message });
      }
    };
    const timer = window.setInterval(() => {
      if (!terminalStatuses.has(selectedTask.task_status)) void refresh();
    }, 2200);
    void refresh();
    return () => {
      cancelled = true;
      window.clearInterval(timer);
    };
  }, [selectedTask?.id, selectedTask?.task_status]);

  useEffect(() => {
    if (!selectedTask || tab !== "results") return;
    api.table(selectedTask.id, resultType, tableOffset)
      .then(setTable)
      .catch(() => setTable(null));
  }, [selectedTask?.id, tab, resultType, tableOffset]);

  const filteredProjects = useMemo(() => {
    const needle = searchTerm.trim().toLowerCase();
    return projects.filter((project) =>
      !needle || \`\${project.name} \${project.description}\`.toLowerCase().includes(needle)
    );
  }, [projects, searchTerm]);

  const projectTasks = useMemo(
    () => tasks.filter((task) => task.project_id === selectedProject?.id),
    [tasks, selectedProject?.id]
  );

  async function handleCreateProject(event: FormEvent) {
    event.preventDefault();
    if (!projectName.trim()) return;
    setBusy(true);
    try {
      const project = await api.createProject({
        name: projectName.trim(),
        description: projectDescription,
        organism: projectOrganism
      });
      setProjectName("");
      setProjectDescription("");
      await refreshBase();
      setSelectedProject(project);
      setView("workspace");
      setNotice({ kind: "success", text: "Research project created." });
    } catch (error) {
      setNotice({ kind: "error", text: (error as Error).message });
    } finally {
      setBusy(false);
    }
  }

  async function handleUpload(role: string, fileList: FileList | null) {
    if (!selectedProject || !fileList?.length) return;
    setBusy(true);
    try {
      const uploaded: Dataset[] = [];
      for (const file of Array.from(fileList)) {
        uploaded.push(await api.upload(selectedProject.id, role, file));
      }
      await refreshProject(selectedProject.id);
      if (role === "counts_matrix" && uploaded[0]) setCountsDatasetId(uploaded[0].id);
      if (role === "sample_metadata" && uploaded[0]) setMetadataDatasetId(uploaded[0].id);
      if (role === "fastq") setFastqDatasetIds((previous) => [...previous, ...uploaded.map((item) => item.id)]);
      setNotice({ kind: "success", text: \`Uploaded \${uploaded.length} file(s).\` });
    } catch (error) {
      setNotice({ kind: "error", text: (error as Error).message });
    } finally {
      setBusy(false);
    }
  }

  async function handleCreateTask(event: FormEvent) {
    event.preventDefault();
    if (!selectedProject || !researchQuestion.trim()) return;
    if (inputType === "count_matrix" && (!countsDatasetId || !metadataDatasetId)) {
      setNotice({ kind: "error", text: "Upload and select both a count matrix and sample metadata file." });
      return;
    }
    if (inputType === "fastq" && fastqDatasetIds.length === 0) {
      setNotice({ kind: "error", text: "Upload at least one FASTQ file." });
      return;
    }
    if (inputType === "fastq" && !metadataDatasetId) {
      setNotice({ kind: "error", text: "Upload and select a sample metadata file with sample_id and condition columns." });
      return;
    }
    setBusy(true);
    try {
      const body: Record<string, unknown> = {
        project_id: selectedProject.id,
        task_name: inputType === "count_matrix" ? "Bulk RNA-seq count matrix analysis" : "FASTQ preflight",
        research_question: researchQuestion,
        input_type: inputType,
        organism: projectOrganism
      };
      if (inputType === "count_matrix") {
        body.counts_dataset_id = countsDatasetId;
        body.metadata_dataset_id = metadataDatasetId;
        body.analysis_config = {
          sample_id_column: "sample_id",
          condition_column: "condition",
          control_group: controlGroup,
          treatment_group: treatmentGroup,
          batch_column: batchColumn.trim() || null,
          counts_kind: countsKind,
          raw_counts_provenance_confirmed: provenanceConfirmed,
          matrix_orientation: orientation,
          alpha: 0.05,
          min_abs_log2_fold_change: 1,
          min_count: 10,
          min_samples: minReplicates
        };
      } else {
        body.fastq_dataset_ids = fastqDatasetIds;
        body.metadata_dataset_id = metadataDatasetId;
      }
      const task = await api.createTask(body);
      setSelectedTask(task);
      setResultType(inputType === "fastq" ? "fastq_samplesheet" : "differential_expression");
      setTableOffset(0);
      setTab("overview");
      await refreshBase();
      setNotice({ kind: "success", text: "Research task submitted to the local worker." });
    } catch (error) {
      setNotice({ kind: "error", text: (error as Error).message });
    } finally {
      setBusy(false);
    }
  }

  async function handleApproval(approved: boolean) {
    if (!selectedTask) return;
    setBusy(true);
    try {
      const task = await api.approve(selectedTask.id, approved, approved ? "Approved by user in Research Workspace." : "Rejected by user.");
      setSelectedTask(task);
      setNotice({ kind: "success", text: approved ? "Approval recorded. Workflow will resume." : "Research plan rejected." });
    } catch (error) {
      setNotice({ kind: "error", text: (error as Error).message });
    } finally {
      setBusy(false);
    }
  }

  async function handleCancel() {
    if (!selectedTask) return;
    try {
      const task = await api.cancel(selectedTask.id);
      setSelectedTask(task);
      setNotice({ kind: "info", text: "Cancellation request recorded. Running computation stops at the next workflow stage boundary." });
    } catch (error) {
      setNotice({ kind: "error", text: (error as Error).message });
    }
  }

  async function handleRetry() {
    if (!selectedTask) return;
    setBusy(true);
    try {
      const task = await api.retry(selectedTask.id);
      setSelectedTask(task);
      setTab("overview");
      await refreshBase();
      setNotice({
        kind: "success",
        text: "A new task was created from the original Count Matrix inputs. The original task and its event history were preserved."
      });
    } catch (error) {
      setNotice({ kind: "error", text: (error as Error).message });
    } finally {
      setBusy(false);
    }
  }

  function openProject(project: Project) {
    setSelectedProject(project);
    setProjectOrganism(project.organism ?? "hsapiens");
    setSelectedTask(null);
    setView("workspace");
    setTab("overview");
    setCountsDatasetId("");
    setMetadataDatasetId("");
    setFastqDatasetIds([]);
  }

  function openTask(task: ResearchTask) {
    const project = projects.find((item) => item.id === task.project_id);
    if (project) setSelectedProject(project);
    setSelectedTask(task);
    setResultType(task.input_type === "fastq" ? "fastq_samplesheet" : "differential_expression");
    setTableOffset(0);
    setView("workspace");
    setTab("overview");
  }

  const taskNeedsPolling = selectedTask && !terminalStatuses.has(selectedTask.task_status);
  const resultTypes = useMemo(
    () => results.filter((item) => !item.result_type.startsWith("plot:")),
    [results]
  );

  return (
    <div className="app-shell">
      <aside className="sidebar">
        <button className="brand" onClick={() => { setView("dashboard"); setSelectedTask(null); }}>
          <span className="brand-mark"><Icon name="flask" /></span>
          <span><strong>BioResearch</strong><small>Agent Workspace</small></span>
        </button>
        <div className="side-section-label">WORKSPACE</div>
        <button className={\`nav-item \${view === "dashboard" ? "selected" : ""}\`} onClick={() => { setView("dashboard"); setSelectedTask(null); }}>
          <Icon name="grid" /> Overview
        </button>
        <button className={\`nav-item \${view === "workspace" ? "selected" : ""}\`} onClick={() => setView("workspace")} disabled={!selectedProject}>
          <Icon name="flask" /> Research workspace
        </button>
        <div className="side-section-row">
          <span className="side-section-label">PROJECTS</span>
          <span className="small-count">{projects.length}</span>
        </div>
        <div className="side-projects">
          {projects.slice(0, 8).map((project) => (
            <button key={project.id} className={\`project-nav \${selectedProject?.id === project.id ? "active" : ""}\`} onClick={() => openProject(project)}>
              <span className="project-dot" /> <span className="project-nav-name">{project.name}</span>
            </button>
          ))}
          {projects.length === 0 && <p className="muted tiny side-empty">Your projects will appear here.</p>}
        </div>
        <div className="sidebar-bottom">
          <div className="connection-card">
            <span className="connection-indicator" />
            <div><strong>Local environment</strong><small>{String(config.python_version ?? "Python")}</small></div>
          </div>
          <div className="sidebar-foot">BioResearch Agent · v0.1.0</div>
        </div>
      </aside>

      <main className="main-area">
        <header className="topbar">
          <div className="breadcrumb">
            <span>BioResearch</span><span className="crumb-sep">/</span>
            {view === "dashboard" ? <strong>Overview</strong> : <><span>Projects</span><span className="crumb-sep">/</span><strong>{selectedProject?.name ?? "Workspace"}</strong></>}
          </div>
          <div className="topbar-right">
            <span className={\`integration-badge \${config.llm_configured ? "ready" : ""}\`}>LLM {config.llm_configured ? "connected" : "not configured"}</span>
            <span className={\`integration-badge \${config.galaxy_configured ? "ready" : ""}\`}>Galaxy {config.galaxy_configured ? "configured" : "not configured"}</span>
            <div className="avatar">BR</div>
          </div>
        </header>

        {notice && (
          <div className={\`notice \${notice.kind}\`} role="status">
            <span>{notice.text}</span>
            <button onClick={() => setNotice(null)} aria-label="Dismiss"><Icon name="close" /></button>
          </div>
        )}

        {view === "dashboard" ? (
          <section className="page-content">
            <div className="page-heading">
              <div><div className="eyebrow">RESEARCH OVERVIEW</div><h1>Good research starts with a clear workflow.</h1><p className="muted">Organize experiments, run traceable analyses, and review biological evidence in one workspace.</p></div>
              <button className="primary-button" onClick={() => { setView("workspace"); setSelectedProject(null); }}>
                <Icon name="plus" /> New project
              </button>
            </div>

            <div className="metric-grid">
              <Metric title="Projects" value={projects.length} caption="Research workspaces" icon="flask" />
              <Metric title="Running tasks" value={tasks.filter((task) => ["queued", "running", "resume_pending"].includes(task.task_status)).length} caption="Queued or processing" icon="activity" />
              <Metric title="Completed" value={tasks.filter((task) => ["succeeded", "completed_with_review_issues"].includes(task.task_status)).length} caption="Analysis tasks" icon="check" />
              <Metric title="Needs review" value={tasks.filter((task) => task.task_status === "awaiting_approval").length} caption="Human approval required" icon="clock" />
            </div>

            <div className="content-grid dashboard-grid">
              <section className="panel">
                <div className="panel-heading">
                  <div><h2>Research projects</h2><p className="muted">Your recent research workspaces</p></div>
                  <span className="subtle-count">{projects.length} total</span>
                </div>
                <div className="search-box"><Icon name="search" /><input value={searchTerm} onChange={(event) => setSearchTerm(event.target.value)} placeholder="Search projects" /></div>
                {filteredProjects.length === 0 ? (
                  <EmptyState title="No projects yet" body="Create a research project to upload datasets and start an analysis." />
                ) : (
                  <div className="project-list">
                    {filteredProjects.map((project) => {
                      const count = tasks.filter((task) => task.project_id === project.id).length;
                      return (
                        <button className="project-card" key={project.id} onClick={() => openProject(project)}>
                          <span className="project-icon"><Icon name="flask" /></span>
                          <span className="project-card-copy"><strong>{project.name}</strong><small>{project.description || "No project description"} </small><small>{project.organism ?? "Organism not specified"} · Updated {formatDate(project.updated_at)}</small></span>
                          <span className="project-card-meta">{count} task{count === 1 ? "" : "s"} <Icon name="arrow" /></span>
                        </button>
                      );
                    })}
                  </div>
                )}
              </section>
              <section className="panel">
                <div className="panel-heading"><div><h2>Recent activity</h2><p className="muted">Persistent task status from the local database</p></div></div>
                {tasks.length === 0 ? <EmptyState title="No task activity" body="Tasks will appear here after you submit a research question." /> : (
                  <div className="activity-list">
                    {tasks.slice(0, 7).map((task) => (
                      <button className="activity-item" key={task.id} onClick={() => openTask(task)}>
                        <span className="activity-icon"><Icon name={task.task_status === "succeeded" ? "check" : "activity"} /></span>
                        <span className="activity-copy"><strong>{task.task_name}</strong><small>{task.current_stage.replaceAll("_", " ")} · {formatDate(task.updated_at)}</small></span>
                        <StatusPill status={task.task_status} />
                      </button>
                    ))}
                  </div>
                )}
              </section>
            </div>

            <div className="lower-grid">
              <div className="info-card">
                <span className="info-icon"><Icon name="activity" /></span>
                <div><strong>Agent execution is traceable</strong><p>See real tool calls, results, handoffs, approval gates, and task status events recorded by the backend.</p></div>
              </div>
              <div className="info-card">
                <span className="info-icon"><Icon name="book" /></span>
                <div><strong>Evidence is source-linked</strong><p>PubMed records retain identifiers and abstracts. Abstract-level retrieval is not presented as full-text review.</p></div>
              </div>
            </div>
          </section>
        ) : (
          <section className="page-content workspace-page">
            {!selectedProject ? (
              <div className="create-project-layout">
                <div className="create-project-intro">
                  <div className="eyebrow">NEW WORKSPACE</div>
                  <h1>Set up your research project.</h1>
                  <p className="muted">Create a project first. Uploaded files, research tasks, evidence, and reports will remain associated with this workspace.</p>
                  <div className="workflow-hint"><span>01</span><p><strong>Upload experiment files</strong><small>Count matrix + sample metadata, or FASTQ inputs.</small></p></div>
                  <div className="workflow-hint"><span>02</span><p><strong>Review the analysis plan</strong><small>QC must pass before the analysis can proceed.</small></p></div>
                  <div className="workflow-hint"><span>03</span><p><strong>Inspect results and evidence</strong><small>Review tables, plots, and literature records.</small></p></div>
                </div>
                <form className="panel create-project-form" onSubmit={handleCreateProject}>
                  <div className="panel-heading"><div><h2>Create project</h2><p className="muted">Project metadata</p></div></div>
                  <label>Project name<input required value={projectName} onChange={(event) => setProjectName(event.target.value)} placeholder="e.g. Drug response RNA-seq" /></label>
                  <label>Description<textarea rows={4} value={projectDescription} onChange={(event) => setProjectDescription(event.target.value)} placeholder="Research background and experimental context" /></label>
                  <label>Organism<select value={projectOrganism} onChange={(event) => setProjectOrganism(event.target.value)}><option value="hsapiens">Homo sapiens</option><option value="mmusculus">Mus musculus</option></select></label>
                  <button className="primary-button full-width" disabled={busy}><Icon name="plus" /> Create research project</button>
                </form>
              </div>
            ) : (
              <div className="workspace-layout">
                <div className="workspace-header">
                  <div><div className="eyebrow">RESEARCH PROJECT</div><h1>{selectedProject.name}</h1><p className="muted">{selectedProject.description || "No description"} · {selectedProject.organism ?? "Organism not specified"}</p></div>
                  <button className="secondary-button" onClick={() => { setSelectedProject(null); setSelectedTask(null); }}>Switch project</button>
                </div>
                <div className="workspace-tabs">
                  <button className={!selectedTask ? "active" : ""} onClick={() => { setSelectedTask(null); setTab("overview"); }}>New analysis</button>
                  {selectedTask && <>
                    <button className={tab === "overview" ? "active" : ""} onClick={() => setTab("overview")}>Task overview</button>
                    <button className={tab === "trace" ? "active" : ""} onClick={() => setTab("trace")}>Execution trace <span>{events.length}</span></button>
                    <button className={tab === "results" ? "active" : ""} onClick={() => setTab("results")}>Results</button>
                    <button className={tab === "evidence" ? "active" : ""} onClick={() => setTab("evidence")}>Evidence <span>{evidence.length}</span></button>
                    <button className={tab === "report" ? "active" : ""} onClick={() => setTab("report")}>Report</button>
                  </>}
                </div>

                {!selectedTask ? (
                  <div className="workspace-columns">
                    <div className="panel analysis-form-panel">
                      <div className="panel-heading"><div><h2>Start a research task</h2><p className="muted">Describe the goal and identify the data inputs.</p></div><span className="step-chip">01 / 03</span></div>
                      <form onSubmit={handleCreateTask}>
                        <label>Research question<textarea required rows={4} value={researchQuestion} onChange={(event) => setResearchQuestion(event.target.value)} /></label>
                        <div className="form-row">
                          <label>Organism<select value={projectOrganism} onChange={(event) => setProjectOrganism(event.target.value)}><option value="hsapiens">Human</option><option value="mmusculus">Mouse</option></select></label>
                          <label>Input type<select value={inputType} onChange={(event) => setInputType(event.target.value as "count_matrix" | "fastq")}><option value="count_matrix">Gene-level count matrix</option><option value="fastq">FASTQ files</option></select></label>
                        </div>

                        {inputType === "count_matrix" ? (
                          <>
                            <div className="section-divider"><span>DATASETS</span></div>
                            <div className="dataset-select-grid">
                              <UploadCard title="Gene count matrix" description="CSV, TSV or TXT" role="counts_matrix" onUpload={(files) => handleUpload("counts_matrix", files)} />
                              <UploadCard title="Sample metadata" description="sample_id, condition, optional batch" role="sample_metadata" onUpload={(files) => handleUpload("sample_metadata", files)} />
                            </div>
                            <div className="form-row">
                              <label>Count matrix<select value={countsDatasetId} onChange={(event) => setCountsDatasetId(event.target.value)}><option value="">Select dataset</option>{datasets.filter((d) => d.role === "counts_matrix").map((d) => <option key={d.id} value={d.id}>{d.file_name}</option>)}</select></label>
                              <label>Sample metadata<select value={metadataDatasetId} onChange={(event) => setMetadataDatasetId(event.target.value)}><option value="">Select dataset</option>{datasets.filter((d) => d.role === "sample_metadata").map((d) => <option key={d.id} value={d.id}>{d.file_name}</option>)}</select></label>
                            </div>
                            <div className="section-divider"><span>EXPERIMENT DESIGN</span></div>
                            <div className="form-row">
                              <label>Control group<input value={controlGroup} onChange={(event) => setControlGroup(event.target.value)} required /></label>
                              <label>Treatment group<input value={treatmentGroup} onChange={(event) => setTreatmentGroup(event.target.value)} required /></label>
                            </div>
                            <div className="form-row">
                              <label>Data type<select value={countsKind} onChange={(event) => setCountsKind(event.target.value)}><option value="unknown">Not confirmed</option><option value="raw_counts">Gene-level raw counts</option><option value="tpm">TPM</option><option value="fpkm">FPKM</option><option value="salmon_quant">Salmon quant.sf</option></select></label>
                              <label>Matrix orientation<select value={orientation} onChange={(event) => setOrientation(event.target.value)}><option value="genes_by_samples">Rows = genes</option><option value="samples_by_genes">Rows = samples</option></select></label>
                            </div>
                            <div className="form-row">
                              <label>Batch column (optional)<input value={batchColumn} onChange={(event) => setBatchColumn(event.target.value)} placeholder="e.g. batch" /></label>
                              <label>Minimum biological replicates<select value={minReplicates} onChange={(event) => setMinReplicates(Number(event.target.value))}><option value={2}>2 per group</option><option value={3}>3 per group</option><option value={4}>4 per group</option></select></label>
                            </div>
                            <label className="check-row"><input type="checkbox" checked={provenanceConfirmed} onChange={(event) => setProvenanceConfirmed(event.target.checked)} /><span><strong>I confirm these are gene-level raw counts.</strong><small>This confirmation must be based on the dataset source/documentation. Integer-valued cells alone are not sufficient.</small></span></label>
                            {(countsKind !== "raw_counts" || !provenanceConfirmed) && <div className="inline-warning">The current PyDESeq2 engine will block analysis unless raw-count type and provenance are both confirmed.</div>}
                          </>
                        ) : (
                          <>
                            <div className="section-divider"><span>FASTQ INPUT</span></div>
                            <UploadCard title="Upload FASTQ / FASTQ.GZ files" description="Single-end, paired-end, and common Illumina lane naming" role="fastq" multiple onUpload={(files) => handleUpload("fastq", files)} />
                            <div className="selected-files">
                              <strong>{fastqDatasetIds.length} FASTQ file(s) selected</strong>
                              {datasets.filter((d) => fastqDatasetIds.includes(d.id)).map((d) => <span key={d.id}>{d.file_name} · {formatBytes(d.file_size)}</span>)}
                            </div>
                            <UploadCard title="Upload FASTQ sample metadata" description="CSV/TSV with sample_id and condition columns" role="sample_metadata" onUpload={(files) => handleUpload("sample_metadata", files)} />
                            <label>Sample metadata<select value={metadataDatasetId} onChange={(event) => setMetadataDatasetId(event.target.value)}><option value="">Select sample metadata</option>{datasets.filter((d) => d.role === "sample_metadata").map((d) => <option key={d.id} value={d.id}>{d.file_name}</option>)}</select></label>
                            <div className="inline-warning">The task performs local FASTQ structure, R1/R2 pairing, lane, and sample metadata checks first. Passing local QC does not upload raw reads. Galaxy execution still requires a configured workflow mapping and a separate explicit remote authorization step.</div>
                          </>
                        )}
                        <button type="submit" className="primary-button full-width" disabled={busy}>{busy ? "Submitting…" : "Create research task"} <Icon name="arrow" /></button>
                      </form>
                    </div>
                    <div className="right-rail">
                      <div className="panel">
                        <div className="panel-heading"><div><h2>Project datasets</h2><p className="muted">Files stored locally</p></div><span className="subtle-count">{datasets.length}</span></div>
                        {datasets.length === 0 ? <EmptyState title="No datasets uploaded" body="Upload a count matrix and matching sample metadata to begin." /> : (
                          <div className="file-list">{datasets.map((d) => <div className="file-row" key={d.id}><span className="file-type-icon"><Icon name="file" /></span><span><strong>{d.file_name}</strong><small>{d.role.replaceAll("_", " ")} · {formatBytes(d.file_size)}</small></span><span className="file-check"><Icon name="check" /></span></div>)}</div>
                        )}
                      </div>
                      <div className="panel">
                        <div className="panel-heading"><div><h2>Recent tasks</h2><p className="muted">This project</p></div></div>
                        {projectTasks.length === 0 ? <p className="muted small-pad">No research tasks yet.</p> : projectTasks.slice(0, 5).map((task) => <button key={task.id} className="compact-task" onClick={() => openTask(task)}><span><strong>{task.task_name}</strong><small>{formatDate(task.created_at)}</small></span><StatusPill status={task.task_status} /></button>)}
                      </div>
                      <div className="tip-card"><strong>Data handling</strong><p>Uploaded files are stored beneath the configured local storage root. The raw count matrix is not sent to the LLM. External analysis services receive only the selected gene identifiers/background as required by the analysis adapters.</p></div>
                    </div>
                  </div>
                ) : tab === "overview" ? (
                  <TaskOverview task={selectedTask} events={events} results={results} onApprove={handleApproval} onCancel={handleCancel} onRetry={handleRetry} busy={busy} />
                ) : tab === "trace" ? (
                  <TraceView events={events} />
                ) : tab === "results" ? (
                  <ResultsView task={selectedTask} results={results} resultTypes={resultTypes} resultType={resultType} setResultType={setResultType} table={table} offset={tableOffset} setOffset={setTableOffset} />
                ) : tab === "evidence" ? (
                  <EvidenceView records={evidence} />
                ) : (
                  <ReportView task={selectedTask} results={results} />
                )}
              </div>
            )}
          </section>
        )}
      </main>
    </div>
  );
}

function Metric({ title, value, caption, icon }: { title: string; value: number; caption: string; icon: string }) {
  return <div className="metric-card"><div className="metric-top"><span>{title}</span><span className="metric-icon"><Icon name={icon} /></span></div><strong>{value}</strong><small>{caption}</small></div>;
}

function EmptyState({ title, body }: { title: string; body: string }) {
  return <div className="empty-state"><span className="empty-icon"><Icon name="file" /></span><strong>{title}</strong><p>{body}</p></div>;
}

function UploadCard({ title, description, role, multiple, onUpload }: {
  title: string; description: string; role: string; multiple?: boolean; onUpload: (files: FileList | null) => void;
}) {
  return (
    <label className="upload-card">
      <span className="upload-icon"><Icon name="upload" /></span>
      <strong>{title}</strong><small>{description}</small>
      <span className="upload-action">Browse files</span>
      <input type="file" multiple={multiple} accept={role === "fastq" ? ".fastq,.fq,.fastq.gz,.fq.gz" : ".csv,.tsv,.txt"} onChange={(event) => { onUpload(event.target.files); event.currentTarget.value = ""; }} />
    </label>
  );
}

function TaskOverview({ task, events, results, onApprove, onCancel, onRetry, busy }: {
  task: ResearchTask; events: AgentEvent[]; results: ResultRecord[];
  onApprove: (approved: boolean) => void; onCancel: () => void; onRetry: () => void; busy: boolean;
}) {
  const qc = task.qc_report ?? {};
  const plan = task.research_plan ?? {};
  const review = task.review_result ?? {};
  const plots = results.filter((item) => item.result_type.startsWith("plot:"));
  const qcGroups = qc.group_counts ?? qc.condition_counts ?? {};
  const isFastq = task.input_type === "fastq";
  const workflowStages = isFastq
    ? ["planning", "fastq_preflight", "human_approval", "galaxy_configuration", "workflow_mapping"]
    : ["planning", "data_qc", "human_approval", "differential_expression", "biology_and_evidence", "scientific_review", "completed"];
  return (
    <div className="task-overview">
      <div className="task-heading-row">
        <div><div className="eyebrow">RESEARCH TASK</div><h2>{task.task_name}</h2><p className="muted">{task.research_question}</p></div>
        <StatusPill status={task.task_status} />
      </div>
      {task.error_message && <div className="inline-warning">{task.error_message}</div>}
      {["failed", "interrupted"].includes(task.task_status) && task.input_type === "count_matrix" && (
        <div className="task-actions">
          <span className="muted">The original task is preserved. A retry creates a separate task and checkpoint.</span>
          <button className="primary-button" disabled={busy} onClick={onRetry}>
            <Icon name="play" /> Retry as new task
          </button>
        </div>
      )}
      <div className="stage-strip">
        {workflowStages.map((stage, index) => {
          const currentIndex = workflowStages.indexOf(task.current_stage);
          const complete = currentIndex > index || task.task_status === "succeeded";
          return <div className={`stage-item ${complete ? "done" : currentIndex === index ? "current" : ""}`} key={stage}><span>{complete ? <Icon name="check" /> : index + 1}</span><small>{stage.replaceAll("_", " ")}</small></div>;
        })}
      </div>
      {task.task_status === "awaiting_approval" && (
        <div className="approval-panel">
          <div><span className="approval-mark"><Icon name="clock" /></span><div><strong>Human approval required</strong><p>QC passed. Review the plan and QC findings below before allowing the next workflow stage to proceed.</p></div></div>
          <div className="approval-actions"><button className="secondary-button" disabled={busy} onClick={() => onApprove(false)}>Reject plan</button><button className="primary-button" disabled={busy} onClick={() => onApprove(true)}><Icon name="check" /> Approve and continue</button></div>
        </div>
      )}
      {!terminalStatuses.has(task.task_status) && task.task_status !== "awaiting_approval" && (
        <div className="task-actions"><span className="muted"><span className="pulse-dot" /> Worker is processing this task.</span><button className="danger-button" onClick={onCancel}><Icon name="cancel" /> Cancel task</button></div>
      )}
      <div className="two-column">
        <section className="panel">
          <div className="panel-heading"><div><h3>Research plan</h3><p className="muted">Generated from the submitted request and task metadata</p></div></div>
          {Object.keys(plan).length === 0 ? <p className="muted">Plan is being generated.</p> : <div className="key-value-list">
            <KeyValue label="Research goal" value={String(plan.research_goal ?? "—")} />
            <KeyValue label="Organism" value={String(plan.organism ?? "Not specified")} />
            <KeyValue label="Input type" value={String(plan.input_type ?? "—")} />
            <KeyValue label="Analysis engine" value={String(plan.analysis_engine ?? "—")} />
            <KeyValue label="Comparison" value={\`\${(plan.comparison as any)?.treatment ?? "?"} vs \${(plan.comparison as any)?.control ?? "?"}\`} />
            <KeyValue label="Method rationale" value={String(plan.method_selection_reason ?? "—")} />
          </div>}
          {Array.isArray(plan.missing_information) && plan.missing_information.length > 0 && <div className="warning-list"><strong>Missing information</strong>{plan.missing_information.map((item: string) => <span key={item}>• {item}</span>)}</div>}
        </section>
        <section className="panel">
          <div className="panel-heading"><div><h3>Data quality report</h3><p className="muted">Deterministic QC checks</p></div>{qc.passed !== undefined && <span className={\`mini-badge \${qc.passed ? "good" : "bad"}\`}>{qc.passed ? "Passed" : "Blocked"}</span>}</div>
          {qc.n_samples !== undefined ? <div className="qc-metrics"><div><strong>{qc.n_samples_selected ?? qc.n_samples}</strong><small>Samples in contrast</small></div><div><strong>{isFastq ? qc.n_files ?? 0 : qc.n_genes ?? 0}</strong><small>{isFastq ? "FASTQ files" : "Genes"}</small></div><div><strong>{Object.keys(qcGroups).length}</strong><small>Groups</small></div></div> : <p className="muted">QC report not available yet.</p>}
          {(qc.blockers ?? []).map((item: string) => <div className="qc-message error" key={item}>{item}</div>)}
          {(qc.warnings ?? []).map((item: string) => <div className="qc-message warning" key={item}>{item}</div>)}
          {Object.keys(qcGroups).length > 0 && <div className="group-counts">{Object.entries(qcGroups).map(([key, value]) => <span key={key}>{key}<strong>{String(value)}</strong></span>)}</div>}
        </section>
      </div>
      {results.length > 0 && (
        <section className="panel result-summary-panel">
          <div className="panel-heading"><div><h3>Analysis outputs</h3><p className="muted">Files registered by the analysis pipeline</p></div><span className="subtle-count">{results.length} outputs</span></div>
          <div className="result-chip-list">{results.map((item) => <a key={item.id} className="result-chip" href={item.download_url} target="_blank" rel="noreferrer"><Icon name="file" />{item.result_type.replaceAll("_", " ")}</a>)}</div>
          {plots.length > 0 && <div className="plot-grid">{plots.map((plot) => <a key={plot.id} href={plot.download_url} target="_blank" rel="noreferrer"><span>{plot.result_type.replace("plot:", "").replaceAll("_", " ")}</span><img src={plot.download_url} alt={plot.result_type} /></a>)}</div>}
        </section>
      )}
      {review.findings && <section className="panel"><div className="panel-heading"><div><h3>Scientific review</h3><p className="muted">Deterministic statistical/result audit</p></div><span className={\`mini-badge \${review.passed ? "good" : "bad"}\`}>{review.passed ? "Passed" : "Issues found"}</span></div>{review.findings.map((item: string) => <div className="review-line" key={item}>{item}</div>)}</section>}
      <section className="panel"><div className="panel-heading"><div><h3>Latest agent activity</h3><p className="muted">Last recorded events</p></div><span className="subtle-count">{events.length} events</span></div>{events.length === 0 ? <p className="muted">Waiting for the worker to emit events.</p> : <div className="event-mini-list">{events.slice(-5).reverse().map((event) => <div key={event.id}><span className="event-time">{formatDate(event.created_at)}</span><strong>{event.agent_name}</strong><span>{event.event_type.replaceAll("_", " ")}</span></div>)}</div>}</section>
    </div>
  );
}

function KeyValue({ label, value }: { label: string; value: string }) {
  return <div className="key-value"><span>{label}</span><strong>{value}</strong></div>;
}

function TraceView({ events }: { events: AgentEvent[] }) {
  return (
    <section className="panel trace-panel">
      <div className="panel-heading"><div><h2>Agent execution trace</h2><p className="muted">Chronological backend events — no UI-generated or synthetic steps.</p></div><span className="subtle-count">{events.length} events</span></div>
      {events.length === 0 ? <EmptyState title="No execution events" body="Events will appear when the backend starts processing the task." /> : (
        <div className="timeline">
          {events.map((event, index) => (
            <div className="timeline-row" key={event.id}>
              <div className="timeline-rail"><span className={\`timeline-dot \${event.status}\`}>{event.status === "success" ? <Icon name="check" /> : index + 1}</span>{index !== events.length - 1 && <i />}</div>
              <div className="timeline-content">
                <div className="timeline-top"><strong>{event.agent_name}</strong><time>{formatDate(event.created_at)}</time><span className={\`event-status \${event.status}\`}>{event.status}</span></div>
                <div className="timeline-event">{event.event_type.replaceAll("_", " ")} {event.tool_name && <span>· Tool: <code>{event.tool_name}</code></span>}</div>
                {Object.keys(event.input_summary ?? {}).length > 0 && <details><summary>Tool inputs / task context</summary><pre>{JSON.stringify(event.input_summary, null, 2)}</pre></details>}
                {Object.keys(event.output_summary ?? {}).length > 0 && <details><summary>Observation / output summary</summary><pre>{JSON.stringify(event.output_summary, null, 2)}</pre></details>}
                {event.duration_ms !== null && <small className="duration">{event.duration_ms} ms</small>}
              </div>
            </div>
          ))}
        </div>
      )}
    </section>
  );
}

function ResultsView({ task, results, resultTypes, resultType, setResultType, table, offset, setOffset }: {
  task: ResearchTask; results: ResultRecord[]; resultTypes: ResultRecord[];
  resultType: string; setResultType: (value: string) => void;
  table: TableResponse | null; offset: number; setOffset: (value: number) => void;
}) {
  const plots = results.filter((item) => item.result_type.startsWith("plot:"));
  return (
    <div className="results-layout">
      <section className="panel">
        <div className="panel-heading"><div><h2>Analysis results</h2><p className="muted">Real output files from the analysis task.</p></div><StatusPill status={task.task_status} /></div>
        {resultTypes.length === 0 ? <EmptyState title="Results not available yet" body="Result tables and visualizations will appear after differential analysis completes." /> : (
          <>
            <div className="table-toolbar">
              <label>Result table<select value={resultType} onChange={(event) => { setResultType(event.target.value); setOffset(0); }}>{resultTypes.filter((r) => r.result_type.endsWith("_genes") || ["differential_expression", "significant_genes", "upregulated_genes", "downregulated_genes", "normalized_counts", "tested_genes", "fastq_samplesheet"].includes(r.result_type)).map((r) => <option key={r.id} value={r.result_type}>{r.result_type.replaceAll("_", " ")}</option>)}</select></label>
              <span>{table?.total ?? "—"} rows</span>
            </div>
            {table ? <div className="table-scroll"><table><thead><tr>{table.columns.map((column) => <th key={column}>{column}</th>)}</tr></thead><tbody>{table.rows.map((row, index) => <tr key={index}>{table.columns.map((column) => <td key={column}>{formatCell(row[column])}</td>)}</tr>)}</tbody></table></div> : <p className="muted">Select an available CSV result to preview it.</p>}
            {table && <div className="pagination"><button className="secondary-button" disabled={offset === 0} onClick={() => setOffset(Math.max(0, offset - 50))}>Previous</button><span>{offset + 1}–{Math.min(offset + table.rows.length, table.total)} of {table.total}</span><button className="secondary-button" disabled={offset + 50 >= table.total} onClick={() => setOffset(offset + 50)}>Next</button></div>}
          </>
        )}
      </section>
      {plots.length > 0 && <section className="panel"><div className="panel-heading"><div><h2>QC and differential plots</h2><p className="muted">Each plot links to the stored PNG output.</p></div></div><div className="plot-grid result-plots">{plots.map((plot) => <a key={plot.id} href={plot.download_url} target="_blank" rel="noreferrer"><span>{plot.result_type.replace("plot:", "").replaceAll("_", " ")}</span><img src={plot.download_url} alt={plot.result_type} /></a>)}</div></section>}
      <section className="panel">
        <div className="panel-heading"><div><h2>Download files</h2><p className="muted">Exports generated by this task</p></div></div>
        <div className="file-list">{results.map((item) => <a className="file-row file-download" key={item.id} href={item.download_url}><span className="file-type-icon"><Icon name="file" /></span><span><strong>{item.result_type.replaceAll("_", " ")}</strong><small>{item.result_type.startsWith("plot:") ? "PNG image" : "Analysis output"}</small></span><span className="download-word">Download</span></a>)}</div>
      </section>
    </div>
  );
}

function formatCell(value: unknown) {
  if (value === null || value === undefined || value === "") return "—";
  if (typeof value === "number") return Number.isFinite(value) ? Number(value.toPrecision(5)).toString() : "—";
  return String(value);
}

function EvidenceView({ records }: { records: EvidenceRecord[] }) {
  return (
    <section className="panel evidence-panel">
      <div className="panel-heading"><div><h2>Evidence center</h2><p className="muted">PubMed source records and abstract-level information.</p></div><span className="subtle-count">{records.length} records</span></div>
      {records.length === 0 ? <EmptyState title="No literature records" body="PubMed retrieval may still be running, disabled, unavailable, or have returned no matches." /> : (
        <div className="paper-list">
          {records.map((record) => (
            <article className="paper-card" key={record.id}>
              <div className="paper-top"><span className="paper-tag">PUBMED ABSTRACT</span><span className="evidence-state">Unassessed</span></div>
              <h3>{record.title}</h3>
              <div className="paper-meta">PMID: {record.source_id ?? "—"} · DOI: {record.metadata?.doi ?? "not supplied"} · Year: {record.metadata?.publication_year ?? "—"}</div>
              <p>{record.metadata?.abstract || record.summary || "No abstract supplied."}</p>
              <div className="paper-bottom">
                <span>{(record.metadata?.authors ?? []).slice(0, 4).join(", ")}</span>
                {record.source_url && <a href={record.source_url} target="_blank" rel="noreferrer">Open PubMed <Icon name="external" /></a>}
              </div>
              <div className="evidence-note">Retrieval record only. The system has not established whether this paper's organism, model, conditions, or findings support the current experiment.</div>
            </article>
          ))}
        </div>
      )}
    </section>
  );
}

function ReportView({ task, results }: { task: ResearchTask; results: ResultRecord[] }) {
  const report = results.find((item) => item.result_type === "research_report");
  return (
    <section className="panel report-panel">
      <div className="panel-heading"><div><h2>Research report</h2><p className="muted">Deterministic Markdown output generated from stored analysis results and evidence records.</p></div></div>
      {report ? (
        <div className="report-ready">
          <span className="report-icon"><Icon name="file" /></span>
          <div><strong>research_report.md</strong><small>Task: {task.id}</small></div>
          <a className="primary-button" href={report.download_url} target="_blank" rel="noreferrer">Open report <Icon name="external" /></a>
        </div>
      ) : <EmptyState title="Report not generated" body="The report is generated after the analysis, enrichment retrieval, and scientific review stages." />}
      <div className="report-contents"><strong>Report sections</strong><ol><li>Research question and study design</li><li>Data quality and experimental design</li><li>Differential expression results</li><li>GO and Reactome enrichment</li><li>PubMed literature records</li><li>Scientific review and limitations</li><li>Generated files and reproducibility notes</li></ol></div>
    </section>
  );
}

export default App;
