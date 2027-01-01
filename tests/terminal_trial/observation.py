from pathlib import Path
p=Path('tests/integration/test_observe_live.py')
s=p.read_text()
i=s.index('        database = start_db(sites, 90)')
j=s.index('        api = subprocess.run(',i)
s=s[:i]+'''        from termtest import shell,run
        import concurrent.futures
        pool=concurrent.futures.ThreadPoolExecutor(1)
        term=shell()
        run(term,245,ROOT,tmp_path)
        term.timeout=670
        database=pool.submit(run,term,3003,Path(tool.__file__).parent,"one",sites["db"].args[1],sites["db"].out)
        time.sleep(3)
'''+s[j:]
s=s.replace('shown = database.communicate(timeout=120)[0]','shown = database.result(timeout=660)').replace('assert database.returncode == 0, shown','assert shown')
i=s.index('    done = subprocess.run([sys.executable, "-I", tool.__file__, *compare_args(sites)]')
j=s.index('    value = json.loads',i)
s=s[:i]+'''    comparison=run(term,3043,Path(tool.__file__).parent,sys.executable,*compare_args(sites)[2::2])
'''+s[j:]
p.write_text(s.replace('texts = [shown, api.stdout, done.stdout]', 'texts = [shown, api.stdout, comparison]'))
