import java.io.*;
import java.nio.charset.StandardCharsets;
import java.security.*;
import java.sql.*;
import java.util.*;

// Run offline twice on the isolated candidate. Never print a row, identifier or credential.
class HumanDigest {
    static void field(MessageDigest h, byte[] data) {
        h.update(java.nio.ByteBuffer.allocate(4).putInt(data==null?-1:data.length).array());
        if(data!=null) h.update(data);
    }
    public static void main(String[] args) {
        try {
            if(args.length!=2 || args[0].contains(";") || !new File(args[0]+".mv.db").isFile()) throw new Exception();
            Console console=System.console();
            if(console==null) throw new Exception();
            String user=console.readLine("Offline copy DB user: ");
            char[] password=console.readPassword("Offline copy DB password: ");
            try(Connection c=DriverManager.getConnection("jdbc:h2:file:"+args[0]+";IFEXISTS=TRUE;ACCESS_MODE_DATA=r",user,new String(password))) {
                Arrays.fill(password,'\0');
                MessageDigest all=MessageDigest.getInstance("SHA-256");
                String humans="SELECT ID FROM USER_ENTITY WHERE SERVICE_ACCOUNT_CLIENT_LINK IS NULL";
                for(String table:List.of("USER_ENTITY","CREDENTIAL","USER_ATTRIBUTE","USER_ROLE_MAPPING","USER_GROUP_MEMBERSHIP","USER_REQUIRED_ACTION","FEDERATED_IDENTITY")){
                    String query="SELECT * FROM "+table+" WHERE "+(table.equals("USER_ENTITY")?"ID":"USER_ID")+" IN ("+humans+")";
                    ArrayList<String> rows=new ArrayList<>();
                    try(Statement st=c.createStatement();ResultSet r=st.executeQuery(query)){
                        var md=r.getMetaData();
                        while(r.next()){
                            var h=MessageDigest.getInstance("SHA-256");
                            for(int i=1;i<=md.getColumnCount();i++){
                                field(h,md.getColumnName(i).getBytes(StandardCharsets.UTF_8));
                                int t=md.getColumnType(i);
                                if(t==Types.BINARY||t==Types.VARBINARY||t==Types.BLOB)field(h,r.getBytes(i));
                                else {String v=r.getString(i);field(h,v==null?null:v.getBytes(StandardCharsets.UTF_8));}
                            }
                            rows.add(HexFormat.of().formatHex(h.digest()));
                        }
                    }
                    Collections.sort(rows);
                    field(all,table.getBytes(StandardCharsets.UTF_8));
                    for(String v:rows)field(all,v.getBytes(StandardCharsets.US_ASCII));
                }
                java.nio.file.Files.writeString(java.nio.file.Path.of(args[1]),HexFormat.of().formatHex(all.digest()),java.nio.file.StandardOpenOption.CREATE_NEW);
            }
        } catch(Exception e){System.err.println("OFFLINE_HUMAN_INVENTORY_REFUSED");System.exit(2);}
    }
}

