import { FormEvent, useState } from "react";
import { api, json, Project } from "../../lib/api";

type Props = {
  projects: Project[];
  selected: string;
  onSelect: (id: string) => void;
  onSave: (project: Project) => void;
  onError: (error: unknown) => void;
};

export default function ProjectPicker({ projects, selected, onSelect, onSave, onError }: Props) {
  const [editing, setEditing] = useState<"create" | "edit" | null>(null);
  const [saving, setSaving] = useState(false);
  const current = projects.find((p) => p.id === selected);
  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    setSaving(true);
    try {
      const project = await api<Project>(editing === "create" ? "/projects" : `/projects/${selected}`,
        json(editing === "create" ? "POST" : "PUT", { name: form.get("name"), instructions: form.get("instructions") }));
      onSave(project);
      setEditing(null);
    } catch (error) {
      onError(error);
    } finally {
      setSaving(false);
    }
  }
  return <div className="project-picker">
    <div className="project-row">
      <select aria-label="Project" value={selected} onChange={(e) => { setEditing(null); onSelect(e.target.value); }}>
        <option value="">Personal chats</option>
        {projects.map((project) => <option key={project.id} value={project.id}>{project.name}</option>)}
      </select>
      {current && <button type="button" className="icon-button" aria-label="Edit project" title="Edit project" onClick={() => setEditing("edit")}>
        <svg width="14" height="14" viewBox="0 0 16 16" aria-hidden="true"><path d="M10.5 2.5l3 3L6 13H3v-3z" fill="none" stroke="currentColor" strokeWidth="1.4" strokeLinejoin="round" /></svg>
      </button>}
      <button type="button" className="icon-button" aria-label="New project" title="New project" onClick={() => setEditing("create")}>
        <svg width="16" height="16" viewBox="0 0 16 16" aria-hidden="true"><path d="M8 3v10M3 8h10" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" /></svg>
      </button>
    </div>
    {editing && <form onSubmit={submit} key={editing + selected}>
      <label>Project name<input name="name" required maxLength={120} autoFocus defaultValue={editing === "edit" ? current?.name : ""} /></label>
      <label>Shared instructions<textarea name="instructions" rows={3} maxLength={4000} defaultValue={editing === "edit" ? current?.instructions : ""} /></label>
      <button disabled={saving}>Save project</button>
      <button type="button" onClick={() => setEditing(null)}>Cancel</button>
    </form>}
  </div>;
}
