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
    <div
      style={{
        display: 'flex',
        flexDirection: 'column',
        gap: '4px',
        flex: '0 1 auto',
        minWidth: 0,
        maxWidth: '100%',
      }}
    >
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
          className="sv-select-clipped"
          aria-label="프로젝트"
          data-testid="project-selector"
          title={selectedProject?.name || undefined}
          value={projectId}
          onChange={(e) => onSelectProject(e.target.value)}
          style={{
            flex: '0 1 auto',
            minWidth: 0,
            maxWidth: '100%',
            padding: '4px 26px 4px 8px',
            overflow: 'hidden',
            textOverflow: 'ellipsis',
            whiteSpace: 'nowrap',
            boxSizing: 'border-box',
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
      {selectedProject && (
        <span
          data-testid="project-selector-selected-name"
          style={{
            fontSize: '0.75rem',
            color: 'var(--color-text-secondary)',
            overflowWrap: 'anywhere',
            wordBreak: 'break-word',
            maxWidth: '100%',
          }}
        >
          {selectedProject.name}
        </span>
      )}
    </div>
  );
};
