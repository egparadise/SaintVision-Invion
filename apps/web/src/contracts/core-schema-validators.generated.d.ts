/* Generated from contracts/v1alpha1/core.schema.json via ajv/dist/standalone. Do not edit by hand. */
import type { ProjectNodeCertificateObservationResponse } from './node-certificate-observation';
import type { TerminalBrowserOutput } from '../../../../packages/contracts-ts/src';

export interface StandaloneSchemaValidator<T> {
  (data: unknown): data is T;
  errors?: Array<{ instancePath?: string; schemaPath?: string; keyword?: string; message?: string }> | null;
}

export declare const validateProjectNodeCertificateObservationResponse: StandaloneSchemaValidator<ProjectNodeCertificateObservationResponse>;
export declare const validateTerminalBrowserOutput: StandaloneSchemaValidator<TerminalBrowserOutput>;
