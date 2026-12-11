import React, { Component, ReactElement } from "react";
import {
    Layout,
    Pagination,
    Row,
    Space,
    Table,
    Col,
    Button,
    Switch,
    Tag,
    message,
    ConfigProvider,
    Input,
    Select,
} from "antd";
import { Link, RouteComponentProps } from "react-router-dom";
import "./styles.scss";
import history from "../../history";
import { ApiService } from "../../services";
import {
    ApiProjectsSpidersCronjobsUpdateRequest,
    ApiProjectsSpidersCronjobsDeleteRequest,
    ApiProjectsSpidersCronjobsRunOnceRequest,
    SpiderCronJobUpdateStatusEnum,
    ApiProjectsCronjobsRequest,
    ApiProjectsCronjobsStatusEnum,
    SpiderCronJobStatusEnum,
    ApiProjectsReadRequest,
    ProjectCronJob,
    SpiderCronJob,
    Project,
    Spider,
} from "../../services/api";
import {
    resourceNotAllowedNotification,
    incorrectDataNotification,
    invalidDataNotification,
    Spin,
    PaginationItem,
    RouteParams,
} from "../../shared";
import CronjobCreateModal from "../CronjobCreateModal";
import { convertDateToString } from "../../utils";
import { TourStore } from "../../tour";

const { Content } = Layout;

interface SpiderData {
    sid: number;
    name: string;
}

interface BaseInfo {
    spider: SpiderData;
    cid: number | undefined;
}

interface TagsData {
    name: string;
}

interface Args {
    name: string;
    value: string;
}

interface SpiderCronJobData {
    id: BaseInfo;
    key: number | undefined;
    date: string;
    status: string | undefined;
    schedule: string | undefined;
    dataExpiryDays: number | undefined | null;
    dataStatus: string | undefined;
    tags: TagsData[] | undefined;
    args: Args[] | undefined;
    resourceTier: string | undefined;
}

interface ProjectCronJobListPageState {
    name: string;
    cronjobs: SpiderCronJobData[];
    selectedRows: SpiderCronJobData[];
    loadedCronjobs: boolean;
    count: number;
    current: number;
    loading: boolean;
    page: number;
    search: string;
    statusFilter: ApiProjectsCronjobsStatusEnum | undefined;
    spiderFilter: number | undefined;
    spiders: Spider[];
}

export class ProjectCronJobListPage extends Component<RouteComponentProps<RouteParams>, ProjectCronJobListPageState> {
    PAGE_SIZE = 10;
    state: ProjectCronJobListPageState = {
        name: "",
        cronjobs: [],
        selectedRows: [],
        loadedCronjobs: false,
        count: 0,
        current: 0,
        loading: false,
        page: 1,
        search: "",
        statusFilter: undefined,
        spiderFilter: undefined,
        spiders: [],
    };
    searchTimer: ReturnType<typeof setTimeout> | undefined;
    lastRequest = 0;

    apiService = ApiService();
    projectId: string = this.props.match.params.projectId;
    countKey = 0;
    hourFormat = "HH:mm";
    dateFormat = "MMM D, YYYY";

    dataPersistenceOptions = [
        { label: "1 day", key: 1, value: 1 },
        { label: "1 week", key: 2, value: 7 },
        { label: "1 month", key: 3, value: 30 },
        { label: "3 months", key: 4, value: 90 },
        { label: "6 months", key: 5, value: 180 },
        { label: "1 year", key: 6, value: 365 },
        { label: "Forever", key: 7, value: 720 },
    ];

    repeatOptions = [
        { label: "Hourly", key: 1, value: "hourly" },
        { label: "Daily", key: 2, value: "daily" },
        { label: "Weekly", key: 3, value: "weekly" },
        { label: "Monthly", key: 4, value: "monthly" },
        { label: "Yearly", key: 5, value: "yearly" },
        { label: "Custom ...", key: 6, value: "custom" },
    ];

    recurrenceOptions = [
        { label: "Days", key: 1, value: "days" },
        { label: "Weeks", key: 2, value: "weeks" },
        { label: "Months", key: 3, value: "months" },
        { label: "Years", key: 4, value: "years" },
    ];

    weekOptions = [
        { label: "S", key: 0, value: 0 },
        { label: "M", key: 1, value: 1 },
        { label: "T", key: 2, value: 2 },
        { label: "W", key: 3, value: 3 },
        { label: "T", key: 4, value: 4 },
        { label: "F", key: 5, value: 5 },
        { label: "S", key: 6, value: 6 },
    ];

    columns = [
        {
            title: "ENABLED",
            key: "status",
            dataIndex: "status",
            render: (status: string, cronjob: SpiderCronJobData) => {
                return (
                    <Switch
                        size="small"
                        className="bg-estela-white-low"
                        checked={status === SpiderCronJobStatusEnum.Active}
                        onChange={() => this.updateStatus(cronjob)}
                    />
                );
            },
        },
        {
            title: "SCHEDULED JOB",
            dataIndex: "info",
            key: "info",
            render: (info: BaseInfo): ReactElement => (
                <Link
                    to={`/projects/${this.projectId}/spiders/${info.spider.sid}/cronjobs/${info.cid}`}
                    className="text-estela-blue-medium"
                >
                    Sche-Job-{info.cid}
                </Link>
            ),
        },
        {
            title: "SPIDER",
            dataIndex: "info",
            key: "info",
            render: (info: BaseInfo): ReactElement => (
                <Link to={`/projects/${this.projectId}/spiders/${info.spider.sid}`} className="text-estela-blue-medium">
                    {info.spider.name}
                </Link>
            ),
        },
        {
            title: "RESOURCE TIER",
            dataIndex: "resourceTier",
            key: "resourceTier",
            align: "center" as const,
            render: (tier: string): ReactElement => <Tag color="blue">{(tier || "DEFAULT").toUpperCase()}</Tag>,
        },
        {
            title: "ARGUMENTS",
            dataIndex: "args",
            key: "args",
            render: (args: Args[]): ReactElement => (
                <Content>
                    {args.map((arg: Args, id: number) => (
                        <Tag key={id} className="text-xs text-estela border-estela rounded bg-button-hover">
                            {arg.name}: {arg.value}
                        </Tag>
                    ))}
                </Content>
            ),
        },
        {
            title: "EXPRESSION",
            key: "schedule",
            dataIndex: "schedule",
        },
        {
            title: "TAGS",
            key: "tags",
            dataIndex: "tags",
            render: (tags: TagsData[]): ReactElement => (
                <Content>
                    {tags.map((tag: TagsData, id) => (
                        <Tag key={id} className="text-estela border-estela rounded bg-button-hover">
                            {tag.name}
                        </Tag>
                    ))}
                </Content>
            ),
        },
        {
            title: "PERSISTENCE",
            key: "dataExpiryDays",
            dataIndex: "dataExpiryDays",
            render: (dataExpiryDays: number, cronjob: SpiderCronJobData): ReactElement => (
                <p>{cronjob.dataStatus == "PENDING" ? `${dataExpiryDays} days` : "Forever"}</p>
            ),
        },
    ];

    async componentDidMount(): Promise<void> {
        TourStore.setRoute("cronjobs");
        const requestParams: ApiProjectsReadRequest = { pid: this.projectId };
        this.apiService.apiProjectsRead(requestParams).then(
            (response: Project) => {
                this.setState({ name: response.name });
            },
            (error: unknown) => {
                error;
                resourceNotAllowedNotification();
            },
        );
        this.apiService.apiProjectsSpidersList({ pid: this.projectId, pageSize: 100 }).then(
            (response) => this.setState({ spiders: response.results }),
            () => undefined,
        );
        this.getCronJobs(this.state.page);
    }

    componentWillUnmount(): void {
        if (this.searchTimer) clearTimeout(this.searchTimer);
    }

    onSearchChange = (search: string): void => {
        this.setState({ search });
        if (this.searchTimer) clearTimeout(this.searchTimer);
        this.searchTimer = setTimeout(() => this.onFilterChange(), 300);
    };

    onFilterChange = (): void => {
        this.setState({ page: 1, selectedRows: [] }, () => this.getCronJobs(1));
    };

    getCronJobs = async (page: number): Promise<void> => {
        const { search, statusFilter, spiderFilter } = this.state;
        const requestParams: ApiProjectsCronjobsRequest = {
            pid: this.projectId,
            page,
            pageSize: this.PAGE_SIZE,
            search: search.trim() || undefined,
            status: statusFilter,
            spider: spiderFilter,
        };
        // Typing fires several searches: only the answer to the last one is shown.
        const request = ++this.lastRequest;

        await this.apiService.apiProjectsCronjobs(requestParams).then((response: ProjectCronJob) => {
            if (request !== this.lastRequest) return;
            const data = response.results.map((cronjob: SpiderCronJob, iterator: number) => ({
                key: iterator,
                info: { spider: cronjob.spider, cid: cronjob.cjid },
                date: convertDateToString(cronjob.created),
                status: cronjob.status,
                schedule: cronjob.schedule,
                dataExpiryDays: cronjob.dataExpiryDays,
                dataStatus: cronjob.dataStatus,
                tags: cronjob.ctags,
                args: cronjob.cargs,
                resourceTier: cronjob.resourceTier,
            }));
            const cronjobs: SpiderCronJobData[] = data;
            this.setState({ cronjobs: [...cronjobs], loadedCronjobs: true, count: response.count, current: page });
        });
    };

    updateStatus = (cronjob: SpiderCronJobData): void => {
        const _status =
            cronjob.status == SpiderCronJobUpdateStatusEnum.Disabled
                ? SpiderCronJobUpdateStatusEnum.Active
                : SpiderCronJobUpdateStatusEnum.Disabled;
        const request: ApiProjectsSpidersCronjobsUpdateRequest = {
            cjid: Number(cronjob.info.cid),
            sid: String(cronjob.info.spider.sid),
            pid: this.projectId,
            data: {
                status: _status,
            },
        };
        this.apiService.apiProjectsSpidersCronjobsUpdate(request).then(
            (response) => {
                message.success(`ScheduledJob ${response.cjid} ${response.status}`);
                this.getCronJobs(this.state.page);
            },
            async (error: unknown) => {
                const data = await (error as Response).json();
                const msg = Array.isArray(data?.error) ? data.error[0] : data?.error;
                msg ? invalidDataNotification(msg) : incorrectDataNotification();
            },
        );
    };

    onPageChange = async (page: number): Promise<void> => {
        this.setState({ page: page });
        await this.getCronJobs(page);
    };

    runOnceRows = (): void => {
        this.state.selectedRows.map((row) => {
            this.runOnce(row);
        });
    };

    deleteRows = (): void => {
        this.state.selectedRows.map((row) => {
            this.deleteCronjob(row);
        });
        this.setState({ selectedRows: [] });
    };

    goCronjobDetail = (): void => {
        this.editCronjob(this.state.selectedRows[0]);
    };

    editCronjob = (cronjob: SpiderCronJobData): void => {
        history.push(`/projects/${this.projectId}/spiders/${cronjob.info.spider.sid}/cronjobs/${cronjob.info.cid}`);
    };

    runOnce = (cronjob: SpiderCronJobData): void => {
        const requestParams: ApiProjectsSpidersCronjobsRunOnceRequest = {
            pid: this.projectId,
            sid: String(cronjob.info.spider.sid),
            cjid: Number(cronjob.info.cid),
        };
        this.apiService.apiProjectsSpidersCronjobsRunOnce(requestParams).then(
            async (response: SpiderCronJob) => {
                response;
            },
            (error: unknown) => {
                error;
            },
        );
    };

    deleteCronjob = (cronjob: SpiderCronJobData): void => {
        const requestParams: ApiProjectsSpidersCronjobsDeleteRequest = {
            pid: this.projectId,
            sid: String(cronjob.info.spider.sid),
            cjid: Number(cronjob.info.cid),
        };
        this.apiService.apiProjectsSpidersCronjobsDelete(requestParams).then(
            () => {
                this.getCronJobs(1);
            },
            (error: unknown) => {
                message.error(`Failed action: ${error}`);
            },
        );
    };

    rowSelection = {
        onChange: (selectedRowKeys: React.Key[], selectedRows: SpiderCronJobData[]) => {
            this.setState({ selectedRows: selectedRows });
        },
    };

    render(): JSX.Element {
        const { loadedCronjobs, cronjobs, selectedRows, count, current, search, statusFilter, spiderFilter, spiders } =
            this.state;
        const filtering = !!search.trim() || !!statusFilter || !!spiderFilter;
        return (
            <Content className="bg-metal rounded-2xl">
                {loadedCronjobs ? (
                    <Layout className="bg-white">
                        <Content className="bg-metal rounded-2xl">
                            <div className="lg:m-10 m-6">
                                <Row className="flow-root my-6">
                                    <Col className="float-left">
                                        <p className="text-xl font-medium text-silver float-left">SCHEDULED JOBS</p>
                                    </Col>
                                    <Col className="float-right">
                                        <CronjobCreateModal
                                            projectId={this.projectId}
                                            openModal={false}
                                            spider={null}
                                        />
                                    </Col>
                                </Row>
                                <Content className="bg-white rounded-lg p-4">
                                    <Row className="flex flex-wrap gap-2 mb-4">
                                        <Input.Search
                                            allowClear
                                            className="w-80"
                                            placeholder="Search by spider, argument, tag or ID"
                                            value={search}
                                            onChange={(e) => this.onSearchChange(e.target.value)}
                                            onSearch={() => this.onFilterChange()}
                                        />
                                        <Select
                                            allowClear
                                            showSearch
                                            optionFilterProp="children"
                                            className="w-56"
                                            placeholder="All spiders"
                                            value={spiderFilter}
                                            onChange={(sid?: number) =>
                                                this.setState({ spiderFilter: sid }, this.onFilterChange)
                                            }
                                        >
                                            {spiders.map((spider) => (
                                                <Select.Option key={spider.sid} value={spider.sid}>
                                                    {spider.name}
                                                </Select.Option>
                                            ))}
                                        </Select>
                                        <Select
                                            allowClear
                                            className="w-40"
                                            placeholder="Any status"
                                            value={statusFilter}
                                            onChange={(value?: ApiProjectsCronjobsStatusEnum) =>
                                                this.setState({ statusFilter: value }, this.onFilterChange)
                                            }
                                        >
                                            <Select.Option value={ApiProjectsCronjobsStatusEnum.Active}>
                                                Enabled
                                            </Select.Option>
                                            <Select.Option value={ApiProjectsCronjobsStatusEnum.Disabled}>
                                                Disabled
                                            </Select.Option>
                                        </Select>
                                        {filtering && (
                                            <span className="self-center text-estela-black-medium">
                                                {count} {count === 1 ? "match" : "matches"}
                                            </span>
                                        )}
                                    </Row>
                                    <ConfigProvider
                                        renderEmpty={() => (
                                            <p>{filtering ? "No scheduled jobs match." : "No scheduled jobs yet."}</p>
                                        )}
                                    >
                                        <Table
                                            rowSelection={{
                                                type: "checkbox",
                                                ...this.rowSelection,
                                            }}
                                            columns={this.columns}
                                            dataSource={cronjobs}
                                            pagination={false}
                                            size="small"
                                        />
                                    </ConfigProvider>
                                </Content>
                                <Row className="my-2">
                                    <Space direction="horizontal">
                                        <Button
                                            disabled={selectedRows.length === 0}
                                            onClick={this.deleteRows}
                                            className="bg-estela-red-low border-estela-red-low text-estela-red-full hover:bg-estela-red-low hover:text-estela-red-full hover:border-estela-red-full rounded-2xl"
                                        >
                                            Delete
                                        </Button>
                                        <Button
                                            disabled={selectedRows.length !== 1}
                                            onClick={this.goCronjobDetail}
                                            className="bg-estela-blue-low border-estela-blue-low text-estela-blue-full hover:bg-estela-blue-low hover:text-estela-blue-full hover:border-estela-blue-full rounded-2xl"
                                        >
                                            Edit
                                        </Button>
                                        <Button
                                            disabled={selectedRows.length !== 1}
                                            onClick={this.runOnceRows}
                                            className="bg-estela-blue-low border-estela-blue-low text-estela-blue-full hover:bg-estela-blue-low hover:text-estela-blue-full hover:border-estela-blue-full rounded-2xl"
                                        >
                                            Run once
                                        </Button>
                                        <Button
                                            disabled={selectedRows.length !== 1}
                                            onClick={() => {
                                                const { info } = selectedRows[0] as SpiderCronJobData & {
                                                    info: BaseInfo;
                                                };
                                                history.push(
                                                    `/projects/${this.projectId}/spiders/${info.spider.sid}/cronjobs/${info.cid}?clone`,
                                                );
                                            }}
                                            className="bg-estela-blue-low border-estela-blue-low text-estela-blue-full hover:bg-estela-blue-low hover:text-estela-blue-full hover:border-estela-blue-full rounded-2xl"
                                        >
                                            Clone
                                        </Button>
                                    </Space>
                                </Row>
                                <Pagination
                                    className="pagination"
                                    defaultCurrent={1}
                                    total={count}
                                    current={current}
                                    pageSize={this.PAGE_SIZE}
                                    onChange={this.onPageChange}
                                    showSizeChanger={false}
                                    itemRender={PaginationItem}
                                />
                            </div>
                        </Content>
                    </Layout>
                ) : (
                    <Spin />
                )}
            </Content>
        );
    }
}
