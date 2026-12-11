import React, { useEffect, useState } from "react";
import { Button, Checkbox, Input, Layout, Modal, Radio, Row, Select, Space, Tag, Tooltip, message } from "antd";
import type { CheckboxChangeEvent } from "antd/es/checkbox";
import cronstrue from "cronstrue";

import { ApiService } from "../../services";
import {
    SpiderCronJob,
    SpiderCronJobEnvVarUpdate,
    SpiderCronJobUpdate,
    SpiderCronJobUpdateResourceTierEnum,
    SpiderCronJobUpdateStatusEnum,
    SpiderJobEnvVar,
} from "../../services/api";
import { invalidDataNotification } from "../../shared";
import { handleInvalidDataError } from "../../utils";
import { DEFAULT_RESOURCE_TIER, PREDEFINED_TIERS } from "../../constants";
import Add from "../../assets/icons/add.svg";

const { Content } = Layout;
const { Option } = Select;

interface ArgRow {
    name: string;
    value: string;
}

interface EnvVarRow {
    // Set for a variable the cron job already has: it goes back by reference, so estela keeps
    // its stored value (a masked value never reaches the browser).
    evid?: number | null;
    name: string;
    value: string;
    masked: boolean;
}

export interface EditableCronJob {
    args: ArgRow[];
    envVars: SpiderJobEnvVar[];
    tags: { name: string }[];
    resourceTier: string;
    uniqueCollection: boolean;
    schedule?: string;
}

interface EditCronJobModalProps {
    // "clone" creates a new cron job from this one, with the changes made in the form.
    mode?: "edit" | "clone";
    open: boolean;
    projectId: string;
    spiderId: string;
    cronjobId: number;
    cronjob: EditableCronJob;
    onClose: () => void;
    onSaved: (cronjob?: SpiderCronJob) => void;
}

const PROXY_ENV_VARS = [
    "ESTELA_PROXY_URL",
    "ESTELA_PROXY_PORT",
    "ESTELA_PROXY_USER",
    "ESTELA_PROXY_PASS",
    "ESTELA_PROXY_NAME",
    "ESTELA_PROXIES_ENABLED",
];

const chip = "text-estela-blue-full border-0 bg-estela-blue-low";
const addButton =
    "flex items-center justify-center bg-estela-blue-full border-estela-blue-full stroke-white hover:bg-estela-blue-full hover:border-estela-blue-full hover:stroke-white";

const isValidName = (name: string): boolean => name !== "" && name.indexOf(" ") == -1;

const describe = (schedule: string): string => {
    try {
        return cronstrue.toString(schedule);
    } catch {
        return "Not a valid cron expression";
    }
};

export function EditCronJobModal({
    mode = "edit",
    open,
    projectId,
    spiderId,
    cronjobId,
    cronjob,
    onClose,
    onSaved,
}: EditCronJobModalProps): JSX.Element {
    const apiService = ApiService();
    const [args, setArgs] = useState<ArgRow[]>([]);
    const [envVars, setEnvVars] = useState<EnvVarRow[]>([]);
    const [proxyEnvVars, setProxyEnvVars] = useState<SpiderJobEnvVar[]>([]);
    const [tags, setTags] = useState<string[]>([]);
    const [resourceTier, setResourceTier] = useState<string>(DEFAULT_RESOURCE_TIER);
    const [uniqueCollection, setUniqueCollection] = useState(false);
    const [newArg, setNewArg] = useState<ArgRow>({ name: "", value: "" });
    const [newEnvVar, setNewEnvVar] = useState<EnvVarRow>({ name: "", value: "", masked: false });
    const [newTag, setNewTag] = useState("");
    const [saving, setSaving] = useState(false);
    const [schedule, setSchedule] = useState("");
    const [enabled, setEnabled] = useState(true);
    const cloning = mode === "clone";

    useEffect(() => {
        if (!open) return;
        setArgs(cronjob.args.map((arg) => ({ name: arg.name, value: arg.value })));
        setEnvVars(
            cronjob.envVars
                .filter((ev) => !PROXY_ENV_VARS.includes(ev.name))
                .map((ev) => ({ evid: ev.evid, name: ev.name, value: ev.value ?? "", masked: !!ev.masked })),
        );
        setProxyEnvVars(cronjob.envVars.filter((ev) => PROXY_ENV_VARS.includes(ev.name)));
        setTags(cronjob.tags.map((tag) => tag.name));
        setResourceTier(cronjob.resourceTier || DEFAULT_RESOURCE_TIER);
        setUniqueCollection(cronjob.uniqueCollection);
        setNewArg({ name: "", value: "" });
        setNewEnvVar({ name: "", value: "", masked: false });
        setNewTag("");
        setSchedule(cronjob.schedule || "");
        setEnabled(true);
    }, [open]);

    // Adding a name that is already there replaces it: that is how a value is changed.
    const addArgument = (): void => {
        const name = newArg.name.trim();
        const value = newArg.value.trim();
        if (!isValidName(name) || !value) {
            invalidDataNotification("Invalid argument name/value pair.");
            return;
        }
        setArgs([...args.filter((arg) => arg.name !== name), { name, value }]);
        setNewArg({ name: "", value: "" });
    };

    const addEnvVar = (): void => {
        const name = newEnvVar.name.trim();
        const value = newEnvVar.value.trim();
        if (!isValidName(name) || !value || PROXY_ENV_VARS.includes(name)) {
            invalidDataNotification("Invalid environment variable name/value pair.");
            return;
        }
        const previous = envVars.find((ev) => ev.name === name);
        // A masked variable stays masked: its value was never shown.
        const masked = newEnvVar.masked || !!previous?.masked;
        setEnvVars([...envVars.filter((ev) => ev.name !== name), { name, value, masked }]);
        setNewEnvVar({ name: "", value: "", masked: false });
    };

    const addTag = (): void => {
        const name = newTag.trim();
        if (!name) {
            invalidDataNotification("Invalid tag name.");
            return;
        }
        if (!tags.includes(name)) setTags([...tags, name]);
        setNewTag("");
    };

    const envVarsToSend = (): SpiderCronJobEnvVarUpdate[] => [
        ...envVars.map((ev) =>
            ev.evid ? { evid: ev.evid, name: ev.name } : { name: ev.name, value: ev.value, masked: ev.masked },
        ),
        // Proxy settings are kept as they are.
        ...proxyEnvVars.map((ev) => ({ evid: ev.evid, name: ev.name })),
    ];

    const save = (): void => {
        const data: SpiderCronJobUpdate = {
            cargs: args,
            cenvVars: envVarsToSend(),
            ctags: tags.map((name) => ({ name })),
            resourceTier: resourceTier as SpiderCronJobUpdateResourceTierEnum,
            uniqueCollection,
        };
        setSaving(true);
        const request = { pid: projectId, sid: spiderId, cjid: cronjobId };
        const saved = cloning
            ? apiService.apiProjectsSpidersCronjobsClone({
                  ...request,
                  data: {
                      ...data,
                      schedule: schedule.trim(),
                      status: enabled ? SpiderCronJobUpdateStatusEnum.Active : SpiderCronJobUpdateStatusEnum.Disabled,
                  },
              })
            : apiService.apiProjectsSpidersCronjobsUpdate({ ...request, data });
        saved
            .then(
                (response: SpiderCronJob | SpiderCronJobUpdate) => {
                    message.success(cloning ? `Sche-Job-${response.cjid} created` : "Scheduled job updated");
                    onSaved(cloning ? (response as SpiderCronJob) : undefined);
                },
                (error: unknown) => handleInvalidDataError(error),
            )
            .finally(() => setSaving(false));
    };

    const proxyName = proxyEnvVars.find((ev) => ev.name === "ESTELA_PROXY_NAME")?.value;

    return (
        <Modal
            style={{ overflow: "hidden", padding: 0 }}
            centered
            width={520}
            open={open}
            title={
                <p className="text-xl text-center mt-2 font-normal">
                    {cloning ? "CLONE SCHEDULED JOB" : "EDIT SCHEDULED JOB"}
                </p>
            }
            onCancel={onClose}
            footer={null}
        >
            <Content className="mx-4">
                <p className="text-sm text-estela-black-medium">
                    {cloning
                        ? `A new scheduled job with the settings of Sche-Job-${cronjobId}, masked variables included. Change what you need before creating it.`
                        : "Changes apply from the next run. Jobs that already ran keep their settings."}
                </p>
                {cloning && (
                    <Content>
                        <p className="text-base my-2">Schedule (UTC)</p>
                        <Input
                            size="large"
                            className="border-estela-blue-full rounded-lg"
                            placeholder="5 4 * * *"
                            value={schedule}
                            onChange={(e) => setSchedule(e.target.value)}
                        />
                        <p className="text-xs text-estela-black-medium mt-1">{describe(schedule)}</p>
                        <Space direction="horizontal" className="mt-4 flex items-center">
                            <p className="text-base mr-2">Enabled</p>
                            <Radio.Group value={enabled} onChange={(e) => setEnabled(e.target.value)}>
                                <Radio value={true}>Yes</Radio>
                                <Radio value={false}>No</Radio>
                            </Radio.Group>
                        </Space>
                    </Content>
                )}
                <Content>
                    <p className="text-base my-2">Resource Tier</p>
                    <Select className="w-full" size="large" value={resourceTier} onChange={setResourceTier}>
                        {PREDEFINED_TIERS.map((tier) => (
                            <Option key={tier.name} value={tier.name}>
                                {tier.name} ({tier.memLimit}){tier.name === DEFAULT_RESOURCE_TIER ? " - Default" : ""}
                            </Option>
                        ))}
                    </Select>
                </Content>
                <Content>
                    <Space direction="horizontal" className="my-4 flex items-center">
                        <p className="text-base mr-2">Unique Collection</p>
                        <Radio.Group value={uniqueCollection} onChange={(e) => setUniqueCollection(e.target.value)}>
                            <Radio value={true}>Yes</Radio>
                            <Radio value={false}>No</Radio>
                        </Radio.Group>
                    </Space>
                </Content>
                <Content>
                    <p className="text-base my-2">Arguments</p>
                    <Space direction="vertical">
                        <Space direction="horizontal" className="flex flex-wrap">
                            {args.map((arg) => (
                                <Tag
                                    className={chip}
                                    closable
                                    key={arg.name}
                                    onClose={() => setArgs(args.filter((a) => a.name !== arg.name))}
                                >
                                    {arg.name}: {arg.value}
                                </Tag>
                            ))}
                        </Space>
                        <Space direction="horizontal">
                            <Input
                                size="large"
                                className="border-estela-blue-full rounded-l-lg"
                                placeholder="name"
                                value={newArg.name}
                                onChange={(e) => setNewArg({ ...newArg, name: e.target.value })}
                            />
                            <Input
                                size="large"
                                className="border-estela-blue-full rounded-r-lg"
                                placeholder="value"
                                value={newArg.value}
                                onChange={(e) => setNewArg({ ...newArg, value: e.target.value })}
                                onPressEnter={addArgument}
                            />
                            <Button
                                shape="circle"
                                size="small"
                                icon={<Add />}
                                className={addButton}
                                onClick={addArgument}
                            ></Button>
                        </Space>
                    </Space>
                </Content>
                <Content>
                    <p className="text-base my-2">Environment Variables</p>
                    <Space direction="vertical">
                        <Space direction="horizontal" className="flex flex-wrap">
                            {envVars.map((ev) => {
                                const remove = () => setEnvVars(envVars.filter((e) => e.name !== ev.name));
                                return ev.masked ? (
                                    <Tooltip key={ev.name} placement="top" title="Masked variable" showArrow={false}>
                                        <Tag className={chip} closable onClose={remove}>
                                            {ev.name}
                                        </Tag>
                                    </Tooltip>
                                ) : (
                                    <Tag className={chip} closable key={ev.name} onClose={remove}>
                                        {ev.name}: {ev.value}
                                    </Tag>
                                );
                            })}
                        </Space>
                        <Space direction="horizontal">
                            <Input
                                size="large"
                                className="border-estela-blue-full rounded-l-lg"
                                placeholder="name"
                                value={newEnvVar.name}
                                onChange={(e) => setNewEnvVar({ ...newEnvVar, name: e.target.value })}
                            />
                            <Input
                                size="large"
                                className="border-estela-blue-full rounded-r-lg"
                                placeholder="value"
                                value={newEnvVar.value}
                                onChange={(e) => setNewEnvVar({ ...newEnvVar, value: e.target.value })}
                                onPressEnter={addEnvVar}
                            />
                            <Checkbox
                                checked={newEnvVar.masked}
                                onChange={(e: CheckboxChangeEvent) =>
                                    setNewEnvVar({ ...newEnvVar, masked: e.target.checked })
                                }
                            >
                                Masked
                            </Checkbox>
                            <Button
                                shape="circle"
                                size="small"
                                icon={<Add />}
                                className={addButton}
                                onClick={addEnvVar}
                            ></Button>
                        </Space>
                        <p className="text-xs text-estela-black-medium">
                            To change a value, add the variable again with the same name.
                        </p>
                    </Space>
                </Content>
                {proxyName && (
                    <Content>
                        <Space direction="horizontal" className="my-2">
                            <p className="text-base">Proxy</p>
                            <Tooltip placement="top" title="Kept as it is" showArrow={false}>
                                <Tag className={chip}>proxy_name: {proxyName}</Tag>
                            </Tooltip>
                        </Space>
                    </Content>
                )}
                <Content>
                    <p className="text-base my-2">Tags</p>
                    <Space direction="horizontal" className="flex flex-wrap mb-2">
                        {tags.map((tag) => (
                            <Tag
                                className={chip}
                                closable
                                key={tag}
                                onClose={() => setTags(tags.filter((t) => t !== tag))}
                            >
                                {tag}
                            </Tag>
                        ))}
                    </Space>
                    <Space direction="horizontal">
                        <Input
                            size="large"
                            className="border-estela-blue-full rounded-lg"
                            placeholder="name"
                            value={newTag}
                            onChange={(e) => setNewTag(e.target.value)}
                            onPressEnter={addTag}
                        />
                        <Button
                            shape="circle"
                            size="small"
                            icon={<Add />}
                            className={addButton}
                            onClick={addTag}
                        ></Button>
                    </Space>
                </Content>
            </Content>
            <Row justify="center" className="mt-6">
                <Button
                    loading={saving}
                    onClick={save}
                    size="large"
                    className="w-48 h-12 mr-1 bg-estela-blue-full text-white hover:text-estela-blue-full hover:border-estela-blue-full rounded-lg"
                >
                    {cloning ? "Create" : "Save changes"}
                </Button>
                <Button
                    size="large"
                    className="w-48 h-12 ml-1 bg-white text-estela-blue-full border-estela-blue-full hover:text-estela-blue-full hover:border-estela-blue-full hover:bg-estela-blue-low rounded-lg"
                    onClick={onClose}
                >
                    Cancel
                </Button>
            </Row>
        </Modal>
    );
}
