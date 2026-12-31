package net.nprometheus;
import android.app.*;
import android.content.*;
import android.net.Uri;
import android.os.Bundle;
import android.widget.*;
import java.net.*;
import java.io.*;

public class Main extends Activity {
    static final String HOST = "http://100.101.95.88";
    static final int LIMIT = 200*1024*1024;
    LinearLayout panel;
    EditText token, repo;
    TextView status;

    public void onCreate(Bundle state) {
        super.onCreate(state);
        if (getPackageName().endsWith(".chat")) {
            startActivity(new Intent(Intent.ACTION_VIEW, Uri.parse(HOST+":3000")));
            finish();
            return;
        }
        ScrollView scroll = new ScrollView(this);
        panel = new LinearLayout(this);
        panel.setOrientation(LinearLayout.VERTICAL);
        int pad = (int)(24*getResources().getDisplayMetrics().density);
        panel.setPadding(pad,pad*2,pad,pad);
        scroll.addView(panel);
        setContentView(scroll);
        label("NPrometheus",28);
        label("Connect Tailscale. Each upload starts indexing and a full evaluation.",16);
        token = field("Upload key");
        token.setInputType(129);
        token.setText(getPreferences(0).getString("key",""));
        button("Choose and send PDF · 200 MiB max", v ->
            startActivityForResult(new Intent(Intent.ACTION_OPEN_DOCUMENT)
                .addCategory(Intent.CATEGORY_OPENABLE).setType("application/pdf"),1));
        repo = field("https://github.com/owner/repo");
        button("Import public C# repository",v -> request("/github",null));
        button("Check latest job",v -> request("/status",null));
        status = label("",17);
    }
    TextView label(String s,int size) {
        TextView t = new TextView(this);
        t.setText(s); t.setTextSize(size); t.setPadding(0,16,0,24);
        panel.addView(t); return t;
    }
    EditText field(String hint) {
        EditText e = new EditText(this);
        e.setSingleLine(); e.setHint(hint); panel.addView(e); return e;
    }
    void button(String s,android.view.View.OnClickListener click) {
        Button b = new Button(this);
        b.setText(s); b.setAllCaps(false); b.setOnClickListener(click); panel.addView(b);
    }
    protected void onActivityResult(int code,int result,Intent data) {
        if(result==RESULT_OK && data!=null && data.getData()!=null) request("/pdf",data.getData());
    }
    void show(String s) { runOnUiThread(() -> status.setText(s)); }
    void request(String path, Uri pdf) {
        String key = token.getText().toString().trim();
        String url = repo.getText().toString().trim();
        if(key.isEmpty()){ show("Enter the upload key first."); return; }
        show("Connecting…");
        new Thread(() -> {
            try {
                HttpURLConnection c=(HttpURLConnection)new URL(HOST+":8787"+path).openConnection();
                c.setInstanceFollowRedirects(false);
                c.setConnectTimeout(10000); c.setReadTimeout(300000);
                c.setRequestProperty("Authorization","Bearer "+key);
                if(!path.equals("/status")){
                    File temp=File.createTempFile("np-",".tmp",getCacheDir());
                    try {
                        try(InputStream in=pdf==null?new ByteArrayInputStream(url.getBytes("UTF-8")):getContentResolver().openInputStream(pdf);
                            OutputStream out=new FileOutputStream(temp)){
                            byte[] buf=new byte[65536]; int total=0,n;
                            while((n=in.read(buf))!=-1){
                                if((total+=n)>LIMIT) throw new IOException("File exceeds 200 MiB");
                                out.write(buf,0,n);
                            }
                        }
                        c.setDoOutput(true); c.setFixedLengthStreamingMode(temp.length());
                        try(OutputStream out=c.getOutputStream()){java.nio.file.Files.copy(temp.toPath(),out);}
                    } finally {temp.delete();}
                }
                int code=c.getResponseCode();
                if(code<300) getPreferences(0).edit().putString("key",key).apply();
                try(BufferedReader r=new BufferedReader(new InputStreamReader(code>=400?c.getErrorStream():c.getInputStream()))){
                    show(r.readLine());
                }
            } catch(Exception ex){show("Request failed. "+ex.getMessage());}
        }).start();
    }
}

