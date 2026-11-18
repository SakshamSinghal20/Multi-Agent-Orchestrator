import { FormEvent, useState } from "react";
import { api, json, Project } from "./api";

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
    <label>Project
      <select value={selected} onChange={(e) => { setEditing(null); onSelect(e.target.value); }}>
        <option value="">Personal chats</option>
        {projects.map((project) => <option key={project.id} value={project.id}>{project.name}</option>)}
      </select>
    </label>
    {editing ? <form onSubmit={submit} key={editing + selected}>
      <label>Project name<input name="name" required maxLength={120} autoFocus defaultValue={editing === "edit" ? current?.name : ""} /></label>
      <label>Shared instructions<textarea name="instructions" rows={3} maxLength={4000} defaultValue={editing === "edit" ? current?.instructions : ""} /></label>
      <button disabled={saving}>Save project</button>
      <button type="button" onClick={() => setEditing(null)}>Cancel</button>
    </form> : <div><button onClick={() => setEditing("create")}>New project</button>
      {current && <button onClick={() => setEditing("edit")}>Edit project</button>}</div>}
  </div>;
}
