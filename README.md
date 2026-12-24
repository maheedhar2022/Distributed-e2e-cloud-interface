# RelayGrid

RelayGrid helps you track updates from devices when the internet is unreliable. You can see which readings arrived, which went missing, and whether a device sent the same reading twice.

## Sample usage: tracking a refrigerated truck

A truck sends a temperature reading every minute. On a stretch of road with poor coverage, some readings arrive late or twice.

| Reading received | What RelayGrid shows |
| --- | --- |
| #41 at 4.0 °C | The latest temperature is 4.0 °C. |
| #43 at 4.6 °C | Reading #42 is missing. The latest temperature is 4.6 °C. |
| #42 at 4.3 °C | The gap is filled. Reading #43 stays current. |
| #42 again | RelayGrid records a duplicate. The trip still has three distinct readings. |

## Try it on Windows

You can run the demo without an AWS account or physical devices. Install Python 3.11, then open PowerShell in the project folder.

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
if (-not (Test-Path .env)) { Copy-Item .env.example .env }
.\.venv\Scripts\python.exe run_local_stack.py
```

Keep PowerShell open and visit [RelayGrid on your computer](http://127.0.0.1:8000/).

For a single sensor reading, [run the Java client](docs/developer-guide.md#send-one-reading-with-java) on a device with JDK 17 or newer.

### Simulate a connection outage

1. Create an account and sign in. In **Devices**, add a device named `Truck sensor`.
2. Open **Simulator**, select your device, and choose **Network outage and reconnect**.
3. Click **Buffer update locally** twice. The browser holds both readings until you click **Reconnect and send**.
4. Open **Events** and select a reading to see when it arrived and how RelayGrid processed it.

To try the truck example, choose **Updates in the wrong order** in the simulator and click **Send test update**. Once both readings appear in **Events**, try **The same update twice**. Look for one new reading with two delivery attempts. Your sequence numbers will depend on the device.

Press **Ctrl+C** in PowerShell to stop the demo. To restart, run the last command again. Local accounts and registered devices survive a restart. Local event history is temporary.

## How it works

The Python API checks each update and places it in an Amazon SQS queue. A background worker checks for duplicates and missing readings, saves the original update in Amazon S3, and records the result in DynamoDB. The local demo uses Moto to simulate these AWS services.

## More guides

- [Connect a device, import live weather, or use the API](docs/developer-guide.md)
- [Run tests and benchmarks](docs/developer-guide.md#tests-and-benchmarks)
- [Deploy a private demo on EC2](infra/DEPLOY.md)
- [Plan a public AWS deployment](DEPLOYMENT_RUNBOOK.md)

## Contributors

<table>
  <tr>
    <td align="center">
      <a href="https://github.com/maheedhar2022">
        <img src="https://github.com/maheedhar2022.png?size=96" width="80" height="80" alt="Maheedhar Panguluri" /><br />
        <strong>Maheedhar Panguluri</strong><br />
        @maheedhar2022
      </a>
    </td>
    <td align="center">
      <a href="https://github.com/purajitmahapatra92">
        <img src="https://github.com/purajitmahapatra92.png?size=96" width="80" height="80" alt="Purajit Mahapatra" /><br />
        <strong>Purajit Mahapatra</strong><br />
        @purajitmahapatra92
      </a>
    </td>
    <td align="center">
      <a href="https://github.com/GitbyDushyanth">
        <img src="https://github.com/GitbyDushyanth.png?size=96" width="80" height="80" alt="Dushyanth" /><br />
        <strong>Dushyanth</strong><br />
        @GitbyDushyanth
      </a>
    </td>
  </tr>
</table>

[View all contributors on GitHub](https://github.com/maheedhar2022/Distributed-e2e-cloud-interface/graphs/contributors)

## GitHub Star Tracker

[![GitHub stars](https://img.shields.io/github/stars/maheedhar2022/Distributed-e2e-cloud-interface?style=for-the-badge&logo=github)](https://github.com/maheedhar2022/Distributed-e2e-cloud-interface/stargazers)
[![GitHub forks](https://img.shields.io/github/forks/maheedhar2022/Distributed-e2e-cloud-interface?style=for-the-badge&logo=github)](https://github.com/maheedhar2022/Distributed-e2e-cloud-interface/forks)

<a href="https://www.star-history.com/#maheedhar2022/Distributed-e2e-cloud-interface&amp;Date">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="https://api.star-history.com/svg?repos=maheedhar2022/Distributed-e2e-cloud-interface&amp;type=date&amp;legend=top-left&amp;theme=dark" />
    <img src="https://api.star-history.com/svg?repos=maheedhar2022/Distributed-e2e-cloud-interface&amp;type=date&amp;legend=top-left" alt="RelayGrid GitHub stars over time" />
  </picture>
</a>
