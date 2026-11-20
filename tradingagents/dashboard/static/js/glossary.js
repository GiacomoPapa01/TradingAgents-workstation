// Plain-Italian explanations of the metrics and words the pages show.
// Keys are short ASCII words; ui.term(key) shows the label with this text on hover and focus.

export const glossary = {
  // ---- returns and risk
  rendimento: { label: "Rendimento", text: "Quanto è cambiato il valore in percentuale nel periodo indicato. Con i dividendi reinvestiti si chiama rendimento totale." },
  rendimento_totale: { label: "Rendimento totale", text: "Variazione del prezzo più i dividendi incassati e reinvestiti. È il numero giusto per confrontare un'azione che paga dividendi con una che non li paga." },
  prezzo_rettificato: { label: "Prezzo rettificato", text: "Prezzo storico corretto per dividendi e frazionamenti, così che i rendimenti calcolati sul passato siano confrontabili con oggi." },
  cagr: { label: "CAGR", text: "Rendimento medio annuo composto: la crescita costante all'anno che porterebbe dal valore iniziale a quello finale. Nasconde gli alti e bassi lungo il percorso." },
  volatilita: { label: "Volatilità", text: "Quanto oscillano i rendimenti, espresso su base annua. Con una volatilità del 20%, in circa due anni su tre il rendimento resta entro 20 punti sopra o sotto la sua media; negli altri anni si allontana di più." },
  drawdown: { label: "Drawdown", text: "La perdita dal massimo precedente: quanto saresti sotto se avessi comprato nel punto più alto. Misura il dolore che bisogna sopportare." },
  max_drawdown: { label: "Ribasso massimo", text: "Il drawdown peggiore del periodo, dal massimo al minimo successivo. Chiediti se avresti resistito senza vendere." },
  recupero: { label: "Tempo di recupero", text: "Quanto tempo è servito per tornare al massimo precedente dopo un ribasso. Può durare anni." },
  sharpe: { label: "Indice di Sharpe", text: "Rendimento in eccesso rispetto a un investimento senza rischio, diviso per la volatilità. Più alto è meglio; sopra 1 è buono, ma misurato sul passato." },
  sortino: { label: "Indice di Sortino", text: "Come lo Sharpe, ma conta solo le oscillazioni verso il basso: non penalizza i rialzi improvvisi." },
  calmar: { label: "Indice di Calmar", text: "Rendimento annuo diviso per il ribasso massimo. Dice quanto rendimento hai avuto per ogni punto di perdita sopportata." },
  beta: { label: "Beta", text: "Quanto lo strumento tende a muoversi rispetto al mercato. Beta 1,5: se il mercato fa -10%, in media questo ha fatto -15%." },
  alfa: { label: "Alfa", text: "Il rendimento in più (o in meno) rispetto a quello che il beta e il mercato avrebbero spiegato. Un alfa positivo e stabile è raro." },
  correlazione: { label: "Correlazione", text: "Quanto due strumenti si muovono insieme, da -1 (opposti) a +1 (identici). Strumenti poco correlati si compensano e riducono il rischio del portafoglio." },
  tracking_error: { label: "Tracking error", text: "Quanto il rendimento si discosta da quello del suo indice di riferimento, su base annua. Per un ETF dovrebbe essere piccolo." },
  benchmark: { label: "Benchmark", text: "Il termine di paragone: di solito un ETF sull'intero mercato mondiale. Se una scelta non lo batte dopo i costi, conviene il benchmark." },
  buy_and_hold: { label: "Comprare e tenere", text: "Comprare una volta e non fare più nulla. È il confronto più onesto per ogni strategia: nei test del 2026 è stato difficile da battere." },
  var: { label: "VaR (valore a rischio)", text: "La perdita che in un periodo viene superata solo raramente, per esempio il 5% delle volte. Non dice quanto si può perdere in quei casi rari." },
  cvar: { label: "CVaR (perdita attesa nella coda)", text: "La perdita media nei casi peggiori oltre il VaR. Dà un'idea di quanto fanno male le giornate davvero brutte." },
  percentile: { label: "Percentile", text: "Il valore sotto il quale cade una certa quota dei casi. Il 10° percentile delle simulazioni è il risultato superato nel 90% dei casi." },
  mediana: { label: "Mediana", text: "Il valore centrale: metà dei casi sta sopra e metà sotto. È meno influenzata dei casi estremi rispetto alla media." },
  montecarlo: { label: "Simulazione Monte Carlo", text: "Migliaia di futuri possibili generati a caso con le caratteristiche del passato. Mostra un ventaglio di esiti, non una previsione." },

  // ---- prices and technical indicators
  prezzo: { label: "Prezzo", text: "L'ultimo prezzo di chiusura disponibile. I dati arrivano da Yahoo Finance con un ritardo." },
  variazione_1g: { label: "Variazione del giorno", text: "Differenza percentuale tra l'ultima chiusura e quella precedente." },
  max_52s: { label: "Massimo e minimo a 52 settimane", text: "Il prezzo più alto e più basso dell'ultimo anno. Il punto sulla barra mostra dove si trova il prezzo di oggi in quell'intervallo." },
  sma: { label: "Media mobile", text: "La media dei prezzi di chiusura degli ultimi N giorni, ricalcolata ogni giorno. Leviga il rumore e mostra la direzione." },
  sma50: { label: "Media a 50 giorni", text: "Media dei prezzi degli ultimi 50 giorni di borsa (circa due mesi e mezzo): la tendenza di medio periodo." },
  sma200: { label: "Media a 200 giorni", text: "Media dei prezzi degli ultimi 200 giorni di borsa (circa dieci mesi): la tendenza di lungo periodo. Un prezzo sopra la media a 200 è spesso letto come trend positivo." },
  rsi: { label: "RSI", text: "Indice di forza relativa, da 0 a 100: confronta i rialzi e i ribassi recenti. Sopra 70 il prezzo è salito molto in fretta, sotto 30 è sceso molto in fretta." },
  macd: { label: "MACD", text: "Differenza tra due medie mobili esponenziali, confrontata con una sua media (il segnale). Sopra il segnale indica slancio al rialzo, sotto al ribasso." },
  atr: { label: "ATR (oscillazione media)", text: "Average True Range: quanto si muove il prezzo in un giorno tipico, compresi i salti tra una chiusura e l'apertura successiva. Utile per mettere uno stop non troppo stretto." },
  bollinger: { label: "Bande di Bollinger", text: "Una media mobile con due bande a due deviazioni standard sopra e sotto. Le bande si allargano quando il mercato si agita." },
  volume: { label: "Volume", text: "Quante azioni o quote sono state scambiate. Volumi alti rendono più facile comprare e vendere a prezzi giusti." },
  momentum: { label: "Momentum", text: "La tendenza di chi è salito di recente a continuare a salire per un po'. Funziona in media, sbaglia spesso nei singoli casi." },

  // ---- valuation and company figures
  capitalizzazione: { label: "Capitalizzazione", text: "Il valore di borsa dell'intera azienda: prezzo per numero di azioni." },
  pe: { label: "P/E (prezzo/utili)", text: "Quanti anni di utili attuali paghi comprando l'azione. 20 significa che paghi 20 volte l'utile annuo. Va confrontato con il settore e con la storia dell'azienda." },
  pe_atteso: { label: "P/E atteso", text: "Prezzo diviso per gli utili che gli analisti stimano per i prossimi dodici mesi. È una stima, spesso ottimista." },
  peg: { label: "PEG", text: "Il P/E diviso per la crescita attesa degli utili. Intorno a 1 la valutazione è in linea con la crescita; molto sopra si paga caro." },
  pb: { label: "Prezzo / patrimonio", text: "Il prezzo diviso per il valore contabile del patrimonio netto per azione. Utile soprattutto per banche e assicurazioni." },
  eps: { label: "Utile per azione (EPS)", text: "L'utile netto dell'azienda diviso per il numero di azioni." },
  ev_ebitda: { label: "EV/EBITDA", text: "Il valore dell'impresa (capitalizzazione più debiti meno liquidità) diviso per il margine operativo lordo. Confronta aziende con debiti diversi meglio del P/E." },
  ricavi: { label: "Ricavi", text: "Il totale delle vendite dell'azienda nel periodo, prima di qualsiasi costo." },
  fcf: { label: "Flusso di cassa libero", text: "Il denaro che resta all'azienda dopo le spese e gli investimenti necessari. È quello che può distribuire, usare per ridurre i debiti o reinvestire." },
  margini: { label: "Margini", text: "La parte dei ricavi che resta come profitto dopo certi costi. Margini alti e stabili indicano un'azienda con potere sui prezzi." },
  margine_lordo: { label: "Margine lordo", text: "Ricavi meno il costo diretto di ciò che si vende, in percentuale dei ricavi." },
  margine_operativo: { label: "Margine operativo", text: "Il profitto della gestione ordinaria, prima di interessi e tasse, in percentuale dei ricavi." },
  margine_netto: { label: "Margine netto", text: "L'utile finale, dopo tutti i costi, gli interessi e le tasse, in percentuale dei ricavi." },
  roe: { label: "ROE", text: "Rendimento del capitale proprio: l'utile diviso per il patrimonio degli azionisti. Sopra il 15% è buono, ma i debiti possono gonfiarlo." },
  roic: { label: "ROIC", text: "Rendimento del capitale investito, sia degli azionisti sia dei creditori. Un ROIC stabilmente sopra il costo del capitale indica un vantaggio competitivo." },
  debito_patrimonio: { label: "Debito / patrimonio", text: "I debiti finanziari divisi per il patrimonio netto. Sopra 2 l'azienda dipende molto dai creditori." },
  current_ratio: { label: "Liquidità corrente", text: "Attività a breve diviso passività a breve. Sotto 1 l'azienda potrebbe faticare a pagare i conti dei prossimi dodici mesi." },
  crescita: { label: "Crescita", text: "Variazione dei ricavi o degli utili rispetto allo stesso periodo dell'anno prima." },
  dividendo: { label: "Rendimento da dividendo", text: "I dividendi pagati in un anno divisi per il prezzo. Un rendimento molto alto può segnalare un dividendo a rischio di taglio." },
  payout: { label: "Payout", text: "La quota degli utili distribuita come dividendo. Sopra l'80-90% resta poco margine se gli utili calano." },
  stacco_cedola: { label: "Stacco della cedola", text: "Il giorno da cui chi compra non ha più diritto al prossimo dividendo. Quel giorno il prezzo scende circa dell'importo del dividendo." },
  target_analisti: { label: "Prezzo obiettivo degli analisti", text: "La media dei prezzi a dodici mesi stimati dagli analisti che seguono il titolo. Storicamente è spesso troppo ottimista." },
  short_float: { label: "Short sul flottante", text: "La quota di azioni in circolazione vendute allo scoperto da chi scommette sul ribasso. Valori alti segnalano scetticismo." },
  trimestrale: { label: "Trimestrale", text: "La pubblicazione dei conti del trimestre. Nei giorni intorno il prezzo può muoversi molto." },

  // ---- company health scores and valuation models
  piotroski: { label: "Punteggio di Piotroski", text: "Nove controlli semplici sul bilancio (utili, cassa, debiti, margini, efficienza). Da 0 a 9: 7 o più indica un'azienda in miglioramento, 2 o meno in difficoltà." },
  altman: { label: "Z-score di Altman", text: "Una formula che combina cinque voci di bilancio per stimare il rischio di fallimento. Sotto 1,8 zona di pericolo, sopra 3 zona tranquilla. Non adatto alle banche." },
  beneish: { label: "M-score di Beneish", text: "Otto rapporti di bilancio che cercano segni di conti 'abbelliti'. Sopra -1,78 merita attenzione: è un campanello, non una prova." },
  dcf: { label: "DCF (flussi di cassa scontati)", text: "Stima del valore di un'azienda sommando i flussi di cassa futuri riportati a oggi. Il risultato dipende molto dalle ipotesi: cambiale e guarda come si muove." },
  tasso_sconto: { label: "Tasso di sconto", text: "Il rendimento che pretendi per il rischio che corri. Più è alto, meno valgono oggi i soldi che arriveranno tra molti anni." },
  valore_terminale: { label: "Valore terminale", text: "Nel DCF, il valore di tutti i flussi oltre gli anni stimati uno per uno. Spesso pesa più di metà del totale: è la parte più incerta." },
  crescita_implicita: { label: "Crescita implicita", text: "La crescita che il prezzo di oggi sta già dando per scontata. Se ti sembra irrealistica, il prezzo è caro o a sconto." },
  margine_sicurezza: { label: "Margine di sicurezza", text: "Lo sconto tra il valore stimato e il prezzo. Serve perché le stime sbagliano: più è ampio, più errore puoi permetterti." },
  sensitivita: { label: "Tabella di sensibilità", text: "Lo stesso calcolo ripetuto con ipotesi diverse, per vedere quanto il risultato dipende da ciascuna." },

  // ---- portfolios and strategies
  diversificazione: { label: "Diversificazione", text: "Distribuire il capitale su strumenti che non si muovono insieme, così che un errore singolo pesi poco." },
  ribilanciamento: { label: "Ribilanciamento", text: "Riportare i pesi del portafoglio a quelli scelti, vendendo ciò che è cresciuto e comprando ciò che è sceso. Costa commissioni e, se in guadagno, tasse." },
  pac: { label: "Piano di accumulo (PAC)", text: "Investire una cifra fissa a intervalli regolari, per esempio ogni mese. Evita di dover scegliere il momento giusto." },
  peso: { label: "Peso", text: "La quota del portafoglio investita in uno strumento. I pesi sommano a 100%." },
  frontiera_efficiente: { label: "Frontiera efficiente", text: "I portafogli che, con gli stessi strumenti, danno il rendimento passato più alto per ogni livello di rischio. Si sposta molto se cambia il periodo usato." },
  risk_parity: { label: "Risk parity", text: "Pesi scelti perché ogni strumento contribuisca allo stesso modo al rischio totale: si dà meno peso a ciò che oscilla di più." },
  varianza_minima: { label: "Varianza minima", text: "La combinazione che nel passato ha oscillato meno. Non guarda il rendimento, per questo è tra le ottimizzazioni più stabili." },
  ottimizzazione: { label: "Ottimizzazione", text: "Cercare i pesi migliori secondo un criterio sui dati passati. Il rischio è trovare ciò che ha funzionato per caso." },
  in_sample: { label: "In-sample", text: "Il periodo di dati usato per scegliere i parametri. I risultati qui sono sempre ottimisti, perché sono stati scelti apposta." },
  out_of_sample: { label: "Out-of-sample", text: "Un periodo di dati tenuto da parte e non usato per la scelta. È la prova onesta: se il risultato crolla qui, la regola non vale." },
  walk_forward: { label: "Walk-forward", text: "Si sceglie sui dati fino a una data, si prova sul periodo successivo, poi si avanza e si ripete. Simula quello che avresti potuto fare davvero." },
  overfitting: { label: "Overfitting", text: "Adattare una regola così bene al passato da catturarne anche il rumore. Il risultato storico è splendido e quello futuro deludente." },
  backtest: { label: "Backtest", text: "Applicare una regola ai prezzi passati per vedere cosa sarebbe successo. Non garantisce nulla sul futuro, ma scarta le idee che non avrebbero funzionato nemmeno prima." },
  orizzonte: { label: "Orizzonte", text: "Per quanto tempo pensi di tenere l'investimento. Con orizzonti brevi i ribassi pesano di più perché non c'è tempo di recuperare." },
  esposizione: { label: "Esposizione", text: "La parte del capitale investita in un mercato, settore, paese o valuta, anche attraverso gli ETF." },

  // ---- instruments and costs
  azione: { label: "Azione", text: "Una quota di proprietà di un'azienda. Il suo valore segue gli utili attesi e l'umore del mercato." },
  etf: { label: "ETF", text: "Un fondo quotato in borsa che di solito replica un indice. Con un solo acquisto possiedi centinaia di titoli a costi bassi." },
  ter: { label: "TER (costo annuo)", text: "Il costo annuo di gestione di un fondo, già tolto dal suo prezzo. 0,20% significa 2 euro all'anno ogni 1.000 investiti." },
  criptovaluta: { label: "Criptovaluta", text: "Una moneta digitale senza utili né bilanci: il prezzo dipende solo da domanda e offerta ed è molto volatile." },
  spread: { label: "Spread", text: "La differenza tra il prezzo a cui puoi comprare e quello a cui puoi vendere nello stesso istante. È un costo nascosto che paghi a ogni operazione." },
  commissione: { label: "Commissione", text: "Quanto paghi all'intermediario per ogni ordine. Su importi piccoli anche una commissione fissa di pochi euro pesa molto." },
  cambio: { label: "Rischio di cambio", text: "Se lo strumento è in dollari e tu ragioni in euro, il risultato dipende anche dal cambio euro-dollaro." },
  tasse: { label: "Tasse sui guadagni", text: "In Italia i guadagni realizzati su azioni ed ETF sono tassati al 26% (12,5% sui titoli di Stato). Vendere in guadagno per ribilanciare ha un costo fiscale." },
  liquidita: { label: "Liquidità", text: "Quanto è facile comprare o vendere senza spostare il prezzo. Anche: i soldi non investiti sul conto." },
  cfd: { label: "CFD", text: "Contratto per differenza: scommetti sul movimento del prezzo senza possedere lo strumento. Ha costi di finanziamento notturni e spesso usa la leva." },
  leva: { label: "Leva", text: "Investire più di quanto hai, con soldi prestati. Moltiplica guadagni e perdite: con leva 5 un calo del 20% azzera il capitale." },
  stop_loss: { label: "Stop loss", text: "Un ordine che vende da solo se il prezzo scende a un livello scelto. Limita la perdita, ma con prezzi che saltano può eseguire più in basso." },
  ordine_mercato: { label: "Ordine al mercato", text: "Un ordine eseguito subito al miglior prezzo disponibile. Rapido, ma il prezzo finale può essere un po' diverso da quello visto." },
  ordine_limite: { label: "Ordine con limite", text: "Un ordine eseguito solo a un prezzo pari o migliore di quello che indichi. Può non essere eseguito." },
  frazioni: { label: "Frazioni di azione", text: "Alcuni intermediari permettono di comprare parte di un'azione, utile quando il prezzo è alto rispetto al budget." },
  dimensione_posizione: { label: "Dimensione della posizione", text: "Quanto capitale mettere su un singolo strumento. Una regola prudente è non superare una quota fissa del totale e sapere in anticipo quanto si rischia." },
  demo: { label: "Conto demo", text: "Un conto con soldi virtuali: gli ordini sono simulati e non costano nulla. Ideale per provare." },

  // ---- agents and app words
  agenti: { label: "Analisi con gli agenti", text: "Un gruppo di modelli linguistici che analizzano il titolo, discutono e danno un giudizio. È a pagamento e nei backtest del 2026 non ha battuto il comprare e tenere." },
  costo_api: { label: "Costo dell'analisi", text: "Quanto paghi al fornitore del modello linguistico per un'analisi. Il valore mostrato prima di avviare è una stima." },
  rating: { label: "Giudizio degli agenti", text: "La raccomandazione finale del portfolio manager: Compra, Sovrappesa, Mantieni, Sottopesa o Vendi. È un'opinione argomentata, non un ordine da eseguire." },
  esito: { label: "Esito misurato", text: "Il rendimento effettivo del titolo nei giorni di borsa successivi all'analisi, confrontato con l'indice." },
  controlli: { label: "Controlli di buon senso", text: "Regole semplici che descrivono la situazione di oggi (trend, eccessi, rischio, valutazione). Non prevedono il prezzo futuro." },
  stima: { label: "Stima", text: "Un numero che dipende da ipotesi: va letto insieme alle ipotesi indicate accanto, mai come previsione." },
  dati_offline: { label: "Dati sul disco", text: "I prezzi già scaricati e salvati sul tuo computer. Le pagine li usano senza ripetere il download." },
};

/** The entry for key ({label, text}) or null. */
export function lookup(key) {
  if (!key) return null;
  return Object.prototype.hasOwnProperty.call(glossary, key) ? glossary[key] : null;
}

/** Every term as [key, {label, text}], sorted by label. */
export function terms() {
  return Object.entries(glossary).sort((a, b) => a[1].label.localeCompare(b[1].label, "it"));
}

export default glossary;
