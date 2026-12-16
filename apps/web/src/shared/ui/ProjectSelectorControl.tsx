import React from 'react';
import type { ProjectItem } from '@/contracts/types';

export interface ProjectSelectorControlProps {
  projects: ProjectItem[];
  projectId: string;
  onSelectProject: (projectId: string) => void;
}

export const ProjectSelectorControl: React.FC<ProjectSelectorControlProps> = ({
  projects,
  projectId,
  onSelectProject,
}) => {
  const selectedProject = projects.find((project) => project.id === projectId);

  return (
    <label
      style={{
        display: 'inline-flex',
        alignItems: 'center',
        gap: '6px',
        flex: '0 1 auto',
        minWidth: 0,
        maxWidth: '100%',
      }}
    >
      <span style={{ flexShrink: 0 }}>프로젝트</span>
      <select
        aria-label="프로젝트"
        data-testid="project-selector"
        title={selectedProject?.name || undefined}
        value={projectId}
        onChange={(e) => onSelectProject(e.target.value)}
        style={{
          flex: '0 1 auto',
          minWidth: 0,
          maxWidth: '100%',
          overflow: 'hidden',
          textOverflow: 'ellipsis',
          whiteSpace: 'nowrap',
        }}
      >
        <option value="">프로젝트 선택</option>
        {projects.map((project) => (
          <option key={project.id} value={project.id}>
            {project.name}
          </option>
        ))}
      </select>
    </label>
  );
};
