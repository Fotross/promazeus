# Principal Software Engineer Technical Challenge

**Version:** 0.1

## Challenge Overview

We have a number of devices (servers), and each device sends the values of the following seven sensors every second:

| Sensor | Value meaning |
| --- | --- |
| CPU usage | Percentage of CPU utilization |
| Memory usage | Percentage of memory used |
| Disk space | Percentage of disk space used |
| Disk activity | Percentage of time the disk was busy reading or writing |
| Incoming network traffic | Percentage of network card capacity |
| Outgoing network traffic | Percentage of network card capacity |
| Fan speed | Percentage of maximum fan speed |

All values are percentages between 0 and 100 so that all sensors can be displayed on a single chart axis.

Build a system that:

1. Receives and stores this data reliably.
2. Allows users to view the chart for any sensor on any device over any time range, from the last 5 minutes up to the previous year. A one-year chart must load in less than one second.

This is a principal-level challenge. In addition to building the system, we want to see how you design a system for several years of operation and for a team, and how you explain your decisions.

## Assignments

### 1. Design and Implementation

The system must be written in **Go**. You may choose the rest of the tools—storage, queue, charting library, and so on—as long as every important choice is documented as an architecture decision record.

The entire system must start on our environment with a single command, for example, using **Docker Compose**.

The following three components must be in the same repository and run with a single command:

1. A device simulator with a configurable number of devices that generates live data and at least several days of historical data.
2. **Smoke tests** demonstrating that data ingestion, storage, and chart display work correctly.
3. Load-testing scripts.

The user interface must also be in the same repository: a single **HTML** file served by the system itself.

The user must be able to:

- Find and select devices using search.
- Select one or more sensors.
- Select a time range from 5 minutes to 1 year.
- View the selected sensors on a single-axis chart.

You may use any charting library.

### 2. Load Testing

Using your simulator, find the maximum number of devices the system can support on your hardware and explain the reasons: where is the bottleneck and why?

Graphs are required. At minimum, provide these three graphs:

- Write rate
- Chart response time
- Resource consumption under load

Also document the hardware specifications on which you performed the tests.

Explain what would break first if the number of devices reached **10,000**, and what you would change.

### 3. Documentation

Write a short document, no more than a few pages, that explains and defends all decisions so that someone can understand the system in your absence.

At a minimum, include:

- The storage choice and its rationale
- How you make the one-year chart load quickly
- An estimate of the data volume and storage cost for one year
- Your assumptions, design limitations, and the work you intentionally did not do
- Architecture decision records for every important technical decision—such as storage, queues, or data aggregation—stored in the repository alongside the code

The document must also include these three sections:

#### Growth Plan

With a team of four and three months, how would you scale the system to 10,000 devices? How would you divide the work, and what would you intentionally not build?

#### Migration Plan

If we had to replace the storage system one year later, how would you do it without service downtime or data loss?

#### Operations

What are the service-quality goals, such as latency and availability? Which alerts should wake someone up in the middle of the night, and which should not?

## Notes

The requirements are intentionally incomplete. Document every assumption you make.

You are free—and expected—to make extensive use of AI tools. However, the device simulator, **Smoke tests**, and load-testing scripts must be included in the repository so that we can reproduce the results ourselves.

In the documentation, state where you used AI assistance and where you did not accept its answer.

Simplicity and sound judgment are more important to us than the number of features. The charts do not need to look highly polished.

For any part you did not have time to complete, document how you would have implemented it.
