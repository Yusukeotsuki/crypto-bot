// GitHub の自動実行を、外（Google Apps Script）から毎時起動する。
// トークンはコードに書かない。「プロジェクトの設定」→「スクリプト プロパティ」の GITHUB_TOKEN に入れる。
const TARGETS = [
  { repo: 'Yusukeotsuki/crypto-bot', workflow: 'tick.yml', when: () => true },            // 仮想通貨：毎時
  { repo: 'Yusukeotsuki/kabu-bot', workflow: 'paper.yml', when: isWeekdayEvening },       // 日本株：平日の17時台（日本時間）
];

function isWeekdayEvening() {
  const now = new Date();
  const day = Number(Utilities.formatDate(now, 'Asia/Tokyo', 'u'));    // 1=月 … 7=日
  const hour = Number(Utilities.formatDate(now, 'Asia/Tokyo', 'H'));
  return day <= 5 && hour === 17;
}

function hourly() {
  const token = PropertiesService.getScriptProperties().getProperty('GITHUB_TOKEN');
  if (!token) throw new Error('スクリプト プロパティ GITHUB_TOKEN がありません');
  const errors = [];
  TARGETS.filter(t => t.when()).forEach(t => {
    const url = `https://api.github.com/repos/${t.repo}/actions/workflows/${t.workflow}/dispatches`;
    const res = UrlFetchApp.fetch(url, {
      method: 'post',
      contentType: 'application/json',
      headers: { Authorization: 'Bearer ' + token, Accept: 'application/vnd.github+json' },
      payload: JSON.stringify({ ref: 'main' }),
      muteHttpExceptions: true,
    });
    const code = res.getResponseCode();
    console.log(`${t.repo} ${t.workflow}: ${code}`);                    // 200 か 204 なら成功
    if (code < 200 || code >= 300) errors.push(`${t.repo}: ${code} ${res.getContentText().slice(0, 200)}`);
  });
  if (errors.length) throw new Error(errors.join(' / '));               // 失敗すると Google からメールが届く
}
