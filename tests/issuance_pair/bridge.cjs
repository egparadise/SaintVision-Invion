// Keep each terminal on the same disposable host for the entire ceremony.
const {DefaultArtifactClient}=require('../../bridge/node_modules/@actions/artifact')
const {spawn}=require('node:child_process')
const fs=require('node:fs')
const path=require('node:path')
const readline=require('node:readline')
module.exports=async function(){
  const client=new DefaultArtifactClient()
  const env=Object.fromEntries(Object.entries(process.env).filter(([k])=>!(/TOKEN|ACTIONS_|SECRET|PASSWORD|KEY/i.test(k))))
  env.DISPOSABLE_PAIR='synthetic-only'
  const linux=process.platform==='linux'
  const py=path.join(process.env.pythonLocation,linux?'bin/python':'python.exe')
  const args=['-B','tests/issuance_pair/terminal.py']
  fs.mkdirSync('bus')
  const child=linux?spawn('sudo',['env','DISPOSABLE_PAIR=synthetic-only','PATH='+env.PATH,py,...args],{env}):spawn(py,args,{env})
  const ended=new Promise(resolve=>child.once('exit',resolve))
  child.stderr.resume()
  for await(const line of readline.createInterface({input:child.stdout})){
    if(/^OK [a-zA-Z0-9 ._-]+$/.test(line)){console.log(line);continue}
    const [,action,label]=/^(SEND|RECV) ([a-z0-9-]+)$/.exec(line)||[]
    if(!action)throw Error('invalid bridge frame')
    const name='wire-'+process.env.GITHUB_RUN_ATTEMPT+'-'+label
    const dir=path.resolve('bus',label)
    console.log(action,name)
    if(action==='SEND'){
      const file=path.join(dir,'public.json')
      if(fs.statSync(file).size>100000 || /PRIVATE KEY|passphrase|password|encrypted\.key/i.test(fs.readFileSync(file,'utf8')))throw Error('unsafe payload')
      await client.uploadArtifact(name,[file],dir,{retentionDays:1})
    }else{
      fs.mkdirSync(dir,{recursive:true})
      for(let count=0;;count++){
        const found=(await client.listArtifacts({latest:true})).artifacts.find(x=>x.name===name)
        if(found){await client.downloadArtifact(found.id,{path:dir});break}
        if(count>250)throw Error('peer deadline')
        await new Promise(r=>setTimeout(r,5000))
      }
    }
    child.stdin.write('OK\n')
  }
  if(await ended!==0)throw Error('terminal stopped')
}
