use anyhow::{ensure, Context, Result};
use serde_json::{json, Value};
use std::time::Duration;
use tokio::process::Command;

const VM: &str = "weilliptic-poc";
const INSPECT: &str = r#"set -eu
df -h / | awk 'NR==2{print $4 " free of " $2}'
sudo -n microk8s kubectl --request-timeout=6s -n writ get pods -l app=weilliptic -o json | jq -ce '[.items[] | {name:.metadata.name,ready:(.status.phase=="Running" and any(.status.conditions[]?;.type=="Ready" and .status=="True"))}]'
"#;
async fn multipass(args: &[&str]) -> Result<String> {
    let mut cmd = Command::new("multipass");
    cmd.args(args).kill_on_drop(true);
    let output = tokio::time::timeout(Duration::from_secs(10), cmd.output())
        .await
        .context("Timed out checking the local VM")?
        .context("Multipass is unavailable")?;
    ensure!(
        output.status.success(),
        "Could not inspect the evaluation VM"
    );
    Ok(String::from_utf8(output.stdout)?)
}

fn nodes(line: &str) -> Result<Vec<Value>> {
    let mut result = vec![];
    for mut pod in serde_json::from_str::<Vec<Value>>(line)? {
        let name = pod["name"].as_str().context("Missing pod name")?;
        pod["role"] = json!(match name.split('-').next() {
            Some("pod") => "validator",
            Some("idempod") => "idempod",
            Some("senate") => "senate",
            Some("sentinel") => "sentinel",
            _ => continue,
        });
        result.push(pod);
    }
    Ok(result)
}

async fn inspect(status: &mut Value) -> Result<()> {
    let list: Value = serde_json::from_str(&multipass(&["list", "--format", "json"]).await?)?;
    let vm = list["list"]
        .as_array()
        .context("Could not list VMs")?
        .iter()
        .find(|vm| vm["name"] == VM)
        .context("No local evaluation VM found")?;
    ensure!(vm["state"] == "Running", "Evaluation VM is stopped");
    status["online"] = json!(true);
    status["host"] = json!(format!(
        "{} · writ namespace",
        vm["ipv4"][0].as_str().unwrap_or("local")
    ));
    let data = multipass(&["exec", VM, "--", "bash", "-lc", INSPECT]).await?;
    let mut lines = data.lines();
    status["disk"] = json!(lines.next().unwrap_or_default());
    let pods = nodes(lines.next().context("No cluster data")?)?;
    if pods.is_empty() {
        status["error"] =
            json!("No disposable Writ nodes found. The local recovery drill is still available.");
    } else if !(14..=15).contains(&pods.len()) || pods.iter().any(|p| p["ready"] != true) {
        status["error"]=json!("Some workloads are unavailable. Kubernetes readiness alone cannot confirm transaction finality.");
    }
    status["nodes"] = json!(pods);
    Ok(())
}

pub async fn read() -> Value {
    let mut status = json!({"vm":VM,"online":false,"host":"","disk":"","nodes":[],"error":""});
    if let Err(e) = inspect(&mut status).await {
        status["error"] = json!(format!("{e}. The local recovery drill is still available."));
    }
    status["observed"] = json!(crate::observe::now_ms().unwrap_or_default() / 1000);
    status
}

#[cfg(test)]
mod tests {
    #[test]
    fn only_weilpod_members_count_as_validators() {
        let pods=super::nodes(r#"[{"name":"idempod-1","ready":true},{"name":"pod-1","ready":false},{"name":"sentinel-0","ready":true},{"name":"senate-2","ready":true},{"name":"other"}]"#).unwrap();
        assert_eq!(pods.len(), 4);
        let validators: Vec<_> = pods.iter().filter(|p| p["role"] == "validator").collect();
        assert_eq!(validators.len(), 1);
        assert_eq!(validators[0]["ready"], false);
    }
}
